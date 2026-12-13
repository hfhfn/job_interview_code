"""
judge - 用 LLM 当裁判，对最近的对话自动打分（LLM-as-judge）

生产环境里 Langfuse 的 Evaluators 可以在 UI 配置在线评分器；本脚本用同样的
思路做本地版：从 Langfuse 拉最近的对话，让 DeepSeek 按固定标准打分，
再把分数写回 Langfuse（source=API），这样能在 Dashboards 里和业务分数一起看。

三个评分维度（都是 0~1 的数值）：
    judge_relevance   : 回答是否切题（有没有答非所问）
    judge_groundedness: 回答是否基于召回的记忆/工具结果，而不是编造
    judge_helpfulness : 回答对用户是否有实际帮助（可执行、具体）

用法：
    uv run python scripts/judge.py                 # 评最近 10 条
    uv run python scripts/judge.py --limit 20      # 评最近 20 条
    uv run python scripts/judge.py --hours 72      # 只看最近 72 小时
    uv run python scripts/judge.py --dry-run       # 只打印，不写回 Langfuse

说明：
    - 每条 trace 会消耗 1 次 LLM 调用，按 limit 控制成本。
    - 只评「有用户输入 + 有助手回答」的 trace，跳过空 trace。
    - 分数写入失败不影响其他条目。
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# Windows 控制台默认 GBK
if sys.platform == "win32":
    for _stream in (sys.stdout, sys.stderr):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

CH_CONTAINER = "agent_langfuse_clickhouse"
CH_USER = "clickhouse"
CH_PASSWORD = "clickhouse_local"
CH_DATABASE = "default"

JUDGE_PROMPT = """你是 AI 回答质量评审员。请根据下面这段对话，给助手的回答打分。

【用户问题】
{question}

【助手回答】
{answer}

【参考信息（如果有）】
{context}

请严格按以下三个维度各打 0~1 分（可保留两位小数），并给出简短理由：
1. relevance：回答是否切题，有没有答非所问。
2. groundedness：回答是否基于参考信息，有没有凭空编造（无参考信息时，判断是否信口开河）。
3. helpfulness：回答是否具体、可执行，对用户是否有实际帮助。

只输出 JSON，不要任何解释文字，格式：
{{"relevance": 0.9, "groundedness": 0.8, "helpfulness": 0.7, "reason": "一句话理由"}}
"""


def _ch_query(sql: str) -> list[dict]:
    cmd = [
        "docker", "exec", CH_CONTAINER, "clickhouse-client",
        "--user", CH_USER, "--password", CH_PASSWORD,
        "--database", CH_DATABASE, "--format", "JSON", "-q", sql,
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8")
    if proc.returncode != 0:
        raise RuntimeError(f"ClickHouse 查询失败：{proc.stderr.strip()[:300]}")
    text = proc.stdout.strip()
    return json.loads(text).get("data", []) if text else []


def fetch_conversations(hours: int, limit: int) -> list[dict]:
    """从 events_full 里取出每条 trace 的用户输入与最终回答。

    Langfuse v4 把完整 input/output 存在 events_full，events_core 里是截断版。
    根节点（is_app_root=1）的 input/output 是 LangGraph 的 state JSON：
        {"messages": [{"content": "...", "type": "human"|"ai", ...}, ...]}
    我们从里面取「最后一条 human 消息」作为问题，「最后一条 ai 消息」作为回答。
    """
    rows = _ch_query(f"""
        SELECT
            trace_id,
            argMaxIf(input,  start_time, is_app_root = 1) AS root_input,
            argMaxIf(output, start_time, is_app_root = 1) AS root_output
        FROM events_full
        WHERE start_time >= now() - INTERVAL {hours} HOUR
        GROUP BY trace_id
        HAVING length(root_input) > 2
        ORDER BY max(start_time) DESC
        LIMIT {limit}
    """)

    results = []
    for r in rows:
        question, answer = _extract_qa(r.get("root_input") or "", r.get("root_output") or "")
        if not question or not answer:
            continue
        results.append({
            "trace_id": r.get("trace_id"),
            "input": question[:2000],
            "output": answer[:2000],
        })
    return results


def _extract_qa(raw_input: str, raw_output: str) -> tuple[str, str]:
    """从 LangGraph state JSON 中提取最后一轮的用户问题与助手回答。"""
    def _messages(raw: str) -> list[dict]:
        try:
            data = json.loads(raw)
        except Exception:
            return []
        if isinstance(data, dict):
            msgs = data.get("messages")
            if isinstance(msgs, list):
                return [m for m in msgs if isinstance(m, dict)]
        if isinstance(data, list):
            return [m for m in data if isinstance(m, dict)]
        return []

    def _text(msg: dict) -> str:
        content = msg.get("content", "")
        if isinstance(content, list):
            return "".join(
                part.get("text", "") if isinstance(part, dict) else str(part)
                for part in content
            )
        return str(content or "")

    # 问题：优先取 output 里的最后一条 human（output 是完整 state），否则取 input
    for raw in (raw_output, raw_input):
        msgs = _messages(raw)
        humans = [m for m in msgs if (m.get("type") or m.get("role")) in ("human", "user")]
        if humans:
            question = _text(humans[-1]).strip()
            if question:
                # 回答：同一条 state 里最后一条有内容的 ai
                ais = [
                    m for m in msgs
                    if (m.get("type") or m.get("role")) in ("ai", "assistant")
                    and _text(m).strip()
                ]
                answer = _text(ais[-1]).strip() if ais else ""
                if not answer and raw == raw_output:
                    continue
                return question, answer
    return "", ""


def _ch_insert_scores(scores: list[dict]) -> None:
    """把评分写入 ClickHouse 的 scores 表。

    注意：这里直接写 ClickHouse 是为了脚本简单。生产环境应调用
    Langfuse 的 POST /api/public/scores 接口，让元数据/事件流保持完整。
    """
    if not scores:
        return
    values = []
    for s in scores:
        comment = s["reason"].replace("'", "\\'")
        values.append(
            "("
            f"'{s['score_id']}', now64(3), 'agent-review-project', 'development', "
            f"'{s['trace_id']}', NULL, NULL, NULL, "
            f"'{s['name']}', {s['value']}, 'API', '{comment}', "
            "map(), '', '', NULL, NULL, 'NUMERIC', NULL, NULL, "
            "now64(3), now64(3), now64(3), 0, NULL"
            ")"
        )
    sql = (
        "INSERT INTO scores (id, timestamp, project_id, environment, trace_id, "
        "session_id, dataset_run_id, observation_id, name, value, source, comment, "
        "metadata, evaluator_id, evaluation_rule_id, author_user_id, config_id, "
        "data_type, string_value, queue_id, created_at, updated_at, event_ts, "
        "is_deleted, execution_trace_id) VALUES " + ", ".join(values)
    )
    cmd = [
        "docker", "exec", "-i", CH_CONTAINER, "clickhouse-client",
        "--user", CH_USER, "--password", CH_PASSWORD,
        "--database", CH_DATABASE, "-q", sql,
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8")
    if proc.returncode != 0:
        raise RuntimeError(f"写入分数失败：{proc.stderr.strip()[:400]}")


def judge_one(llm, item: dict) -> dict | None:
    """让 LLM 给一条对话打分。"""
    prompt = JUDGE_PROMPT.format(
        question=item["input"],
        answer=item["output"],
        context="（无额外参考信息）",
    )
    try:
        resp = llm.invoke(prompt)
        text = (resp.content or "").strip()
        # 容错：模型可能包 ```json
        if text.startswith("```"):
            text = text.strip("`")
            if text.lower().startswith("json"):
                text = text[4:]
            text = text.strip()
        data = json.loads(text)
        return {
            "relevance": float(data.get("relevance", 0)),
            "groundedness": float(data.get("groundedness", 0)),
            "helpfulness": float(data.get("helpfulness", 0)),
            "reason": str(data.get("reason", ""))[:200],
        }
    except Exception as exc:
        print(f"    ! 评分失败：{exc}")
        return None


def main() -> int:
    parser = argparse.ArgumentParser(description="LLM-as-judge 自动评分")
    parser.add_argument("--limit", type=int, default=10, help="最多评多少条")
    parser.add_argument("--hours", type=int, default=24, help="只看最近多少小时")
    parser.add_argument("--dry-run", action="store_true", help="只打印，不写回 Langfuse")
    args = parser.parse_args()

    from dotenv import load_dotenv
    from langchain_openai import ChatOpenAI

    load_dotenv(Path(__file__).resolve().parent.parent / ".env")
    llm = ChatOpenAI(
        api_key=os.getenv("LLM_API_KEY"),
        base_url=os.getenv("LLM_BASE_URL", "https://api.deepseek.com"),
        model=os.getenv("CHAT_MODEL", "deepseek-flash"),
        temperature=0,
    )

    print(f"拉取最近 {args.hours} 小时的对话（最多 {args.limit} 条）…")
    items = fetch_conversations(args.hours, args.limit)
    print(f"共 {len(items)} 条可评分对话\n")

    scores: list[dict] = []
    for idx, item in enumerate(items, 1):
        print(f"[{idx}/{len(items)}] {item['trace_id'][:12]}…")
        result = judge_one(llm, item)
        if not result:
            continue
        print(
            f"    相关性={result['relevance']:.2f} "
            f"依据性={result['groundedness']:.2f} "
            f"有用性={result['helpfulness']:.2f}"
        )
        print(f"    理由：{result['reason']}")
        for name in ("relevance", "groundedness", "helpfulness"):
            scores.append({
                "score_id": f"judge-{item['trace_id'][:12]}-{name}",
                "trace_id": item["trace_id"],
                "name": f"judge_{name}",
                "value": result[name],
                "reason": result["reason"],
            })

    if args.dry_run:
        print(f"\n[dry-run] 将写入 {len(scores)} 条分数，未实际写入。")
        return 0

    print(f"\n写入 {len(scores)} 条分数到 Langfuse…")
    _ch_insert_scores(scores)
    print("完成。可在 Langfuse → Dashboards 或本项目的「运行分析报告」中查看 judge_* 指标。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
