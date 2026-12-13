"""
analysis - Langfuse 追踪数据聚合分析

把 ClickHouse 里的原始事件（events_core / scores）汇总成一份
「初学者也能看懂」的运营报告，供前端看板展示。

设计要点：
    - 按需分析：前端点「生成报告」才查一次，不常驻轮询
    - 口径统一：所有耗时/Token/成本的计算规则集中在本文件，并写进报告
    - 结论导向：不只给数字，还给「是否健康 + 该怎么优化」

数据来源（Langfuse v4）：
    ClickHouse.default.events_core : 每个 span 一行（CHAIN / AGENT / GENERATION / TOOL）
    ClickHouse.default.scores      : 业务分数（recall_count / tool_call_count 等）

注意：Langfuse v4 不再使用 traces / observations 这两张 v3 兼容表。
"""
from __future__ import annotations

import subprocess
from datetime import datetime, timedelta, timezone
from typing import Any

CH_CONTAINER = "agent_langfuse_clickhouse"
CH_USER = "clickhouse"
CH_PASSWORD = "clickhouse_local"
CH_DATABASE = "default"


# ---------------------------------------------------------------------------
# 查询封装
# ---------------------------------------------------------------------------
def _query(sql: str) -> list[dict[str, Any]]:
    """执行 ClickHouse 查询，返回以 TSVWithNames 形式解析的字典列表。"""
    cmd = [
        "docker", "exec", CH_CONTAINER,
        "clickhouse-client",
        "--user", CH_USER,
        "--password", CH_PASSWORD,
        "--database", CH_DATABASE,
        "--format", "JSON",
        "-q", sql,
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8")
    if proc.returncode != 0:
        raise RuntimeError(f"ClickHouse 查询失败：{proc.stderr.strip()[:500]}")

    import json

    text = proc.stdout.strip()
    if not text:
        return []
    return json.loads(text).get("data", [])


def _hours_ago(hours: int) -> str:
    """生成 ClickHouse 可用的时间表达式。"""
    return f"now() - INTERVAL {hours} HOUR"


# ---------------------------------------------------------------------------
# 各维度聚合
# ---------------------------------------------------------------------------
def overview(hours: int) -> dict[str, Any]:
    """总览：请求数、错误率、耗时、Token、成本。"""
    rows = _query(f"""
        SELECT
            uniqExact(trace_id)                                AS traces,
            countIf(type = 'GENERATION')                       AS llm_calls,
            countIf(type = 'TOOL')                             AS tool_calls,
            sum(usage_details['input'])                        AS input_tokens,
            sum(usage_details['output'])                       AS output_tokens,
            sum(usage_details['input_cache_read'])             AS cached_tokens,
            sum(usage_details['output_reasoning'])             AS reasoning_tokens,
            sum(total_cost)                                    AS total_cost,
            countIf(level = 'ERROR')                           AS error_spans,
            count()                                            AS spans
        FROM events_core
        WHERE start_time >= {_hours_ago(hours)}
    """)
    base = rows[0] if rows else {}

    def _num(key: str) -> float:
        value = base.get(key)
        try:
            return float(value) if value not in (None, "") else 0.0
        except (TypeError, ValueError):
            return 0.0

    total_tokens = (
        _num("input_tokens") + _num("output_tokens")
        + _num("cached_tokens") + _num("reasoning_tokens")
    )
    spans = _num("spans")

    return {
        "traces": int(_num("traces")),
        "spans": int(spans),
        "llm_calls": int(_num("llm_calls")),
        "tool_calls": int(_num("tool_calls")),
        "error_spans": int(_num("error_spans")),
        "error_rate": round(_num("error_spans") / spans * 100, 2) if spans else 0.0,
        "tokens": {
            "input": int(_num("input_tokens")),
            "output": int(_num("output_tokens")),
            "cached": int(_num("cached_tokens")),
            "reasoning": int(_num("reasoning_tokens")),
            "total": int(total_tokens),
        },
        "total_cost": round(_num("total_cost"), 6),
    }


def latency_breakdown(hours: int) -> list[dict[str, Any]]:
    """各节点的耗时分布：P50 / P95 / 平均 / 调用次数。

    只看 GENERATION / CHAIN / AGENT / TOOL 这些业务节点，
    用 end_time - start_time 计算单次耗时（秒）。
    """
    rows = _query(f"""
        SELECT
            name,
            type,
            count()                                                       AS calls,
            round(avg(dateDiff('millisecond', start_time, end_time)) / 1000, 3) AS avg_s,
            round(quantile(0.5)(dateDiff('millisecond', start_time, end_time)) / 1000, 3) AS p50_s,
            round(quantile(0.95)(dateDiff('millisecond', start_time, end_time)) / 1000, 3) AS p95_s,
            round(max(dateDiff('millisecond', start_time, end_time)) / 1000, 3) AS max_s
        FROM events_core
        WHERE start_time >= {_hours_ago(hours)}
          AND end_time IS NOT NULL
          AND type IN ('CHAIN', 'AGENT', 'GENERATION', 'TOOL', 'SPAN')
        GROUP BY name, type
        HAVING calls >= 1
        ORDER BY p95_s DESC
        LIMIT 20
    """)
    return [
        {
            "name": r.get("name", ""),
            "type": r.get("type", ""),
            "calls": int(float(r.get("calls") or 0)),
            "avg_s": float(r.get("avg_s") or 0),
            "p50_s": float(r.get("p50_s") or 0),
            "p95_s": float(r.get("p95_s") or 0),
            "max_s": float(r.get("max_s") or 0),
        }
        for r in rows
    ]


def token_breakdown(hours: int) -> list[dict[str, Any]]:
    """各节点的 Token 消耗（按父 span 名归因）。"""
    rows = _query(f"""
        SELECT
            name,
            provided_model_name                        AS model,
            count()                                    AS calls,
            sum(usage_details['input'])                AS input_tokens,
            sum(usage_details['output'])               AS output_tokens,
            sum(usage_details['input_cache_read'])     AS cached_tokens,
            sum(usage_details['output_reasoning'])     AS reasoning_tokens,
            sum(total_cost)                            AS cost
        FROM events_core
        WHERE start_time >= {_hours_ago(hours)}
          AND type = 'GENERATION'
        GROUP BY name, model
        ORDER BY input_tokens DESC
        LIMIT 20
    """)
    result = []
    for r in rows:
        inp = int(float(r.get("input_tokens") or 0))
        out = int(float(r.get("output_tokens") or 0))
        cached = int(float(r.get("cached_tokens") or 0))
        reasoning = int(float(r.get("reasoning_tokens") or 0))
        result.append({
            "name": r.get("name", ""),
            "model": r.get("model", "") or "未知",
            "calls": int(float(r.get("calls") or 0)),
            "input": inp,
            "output": out,
            "cached": cached,
            "reasoning": reasoning,
            "total": inp + out + cached + reasoning,
            "cost": round(float(r.get("cost") or 0), 8),
        })
    return result


def score_summary(hours: int) -> list[dict[str, Any]]:
    """业务分数汇总（recall_count / tool_call_count / request_success ...）。"""
    rows = _query(f"""
        SELECT
            name,
            data_type,
            count()                 AS samples,
            round(avg(value), 3)    AS avg_value,
            round(min(value), 3)    AS min_value,
            round(max(value), 3)    AS max_value
        FROM scores
        WHERE timestamp >= {_hours_ago(hours)}
        GROUP BY name, data_type
        ORDER BY name
    """)
    return [
        {
            "name": r.get("name", ""),
            "data_type": r.get("data_type", ""),
            "samples": int(float(r.get("samples") or 0)),
            "avg": float(r.get("avg_value") or 0),
            "min": float(r.get("min_value") or 0),
            "max": float(r.get("max_value") or 0),
        }
        for r in rows
    ]


def recent_traces(hours: int, limit: int = 10) -> list[dict[str, Any]]:
    """最近若干条 trace 的概览，便于快速下钻。"""
    rows = _query(f"""
        SELECT
            trace_id,
            any(user_id)                                        AS user_id,
            any(session_id)                                     AS session_id,
            any(release)                                        AS release,
            any(environment)                                    AS environment,
            count()                                             AS spans,
            round(max(end_time) - min(start_time), 3)           AS wall_s,
            countIf(type = 'GENERATION')                        AS llm_calls,
            countIf(type = 'TOOL')                              AS tool_calls,
            sum(usage_details['input'])                         AS input_tokens,
            sum(usage_details['output'])                        AS output_tokens,
            countIf(level = 'ERROR')                            AS errors,
            max(start_time)                                     AS started_at
        FROM events_core
        WHERE start_time >= {_hours_ago(hours)}
        GROUP BY trace_id
        HAVING spans > 0 AND wall_s >= 0
        ORDER BY started_at DESC
        LIMIT {limit}
    """)
    return [
        {
            "trace_id": r.get("trace_id", ""),
            "user_id": r.get("user_id", ""),
            "session_id": r.get("session_id", ""),
            "release": r.get("release", ""),
            "environment": r.get("environment", ""),
            "spans": int(float(r.get("spans") or 0)),
            "wall_s": float(r.get("wall_s") or 0),
            "llm_calls": int(float(r.get("llm_calls") or 0)),
            "tool_calls": int(float(r.get("tool_calls") or 0)),
            "input_tokens": int(float(r.get("input_tokens") or 0)),
            "output_tokens": int(float(r.get("output_tokens") or 0)),
            "errors": int(float(r.get("errors") or 0)),
            "started_at": str(r.get("started_at") or ""),
        }
        for r in rows
    ]


# ---------------------------------------------------------------------------
# 诊断规则（把数字翻译成人话）
# ---------------------------------------------------------------------------
def build_diagnoses(
    ov: dict[str, Any],
    latency: list[dict[str, Any]],
    tokens: list[dict[str, Any]],
    scores: list[dict[str, Any]],
) -> list[dict[str, str]]:
    """根据指标给出可执行的优化建议。"""
    findings: list[dict[str, str]] = []

    # 1) 错误率
    if ov["error_rate"] > 5:
        findings.append({
            "level": "critical",
            "title": f"错误率偏高：{ov['error_rate']}%",
            "detail": (
                f"最近 {ov['spans']} 个 span 中有 {ov['error_spans']} 个报错。"
                "建议在 Langfuse 的 Traces 页面按 level=ERROR 筛选，查看具体报错栈。"
            ),
        })

    # 2) 最慢节点
    # 注意：LangGraph / RunnableSequence 这类是「父节点」，耗时天然包含子节点，
    # 直接比较会误判。这里优先看叶子节点（GENERATION / TOOL / 具体业务 CHAIN）。
    PARENT_NAMES = {"LangGraph", "RunnableSequence", "RunnableLambda", "agent"}
    leaves = [
        x for x in latency
        if x["name"] not in PARENT_NAMES and x["type"] in ("GENERATION", "TOOL", "CHAIN", "AGENT")
    ]
    candidates = leaves or latency
    if candidates:
        worst = max(candidates, key=lambda x: x["p95_s"])
        if worst["p95_s"] > 3:
            findings.append({
                "level": "warning",
                "title": f"最慢步骤：{worst['name']}（P95 {worst['p95_s']}s）",
                "detail": (
                    f"该步骤平均 {worst['avg_s']}s、P95 {worst['p95_s']}s、最大 {worst['max_s']}s，"
                    f"共调用 {worst['calls']} 次。"
                    + ("若为 recall/embedding 步骤，注意冷启动（模型首次加载可能 2s+）。"
                       if "recall" in worst["name"].lower() or "embed" in worst["name"].lower()
                       else "若为 LLM 步骤，可考虑精简上下文或开启流式输出。")
                ),
            })
        else:
            findings.append({
                "level": "good",
                "title": f"各步骤耗时正常（最慢 P95 {worst['p95_s']}s）",
                "detail": "没有超过 3 秒的慢步骤。",
            })

    # 3) 缓存命中
    tok = ov["tokens"]
    prompt_tokens = tok["input"] + tok["cached"]
    if prompt_tokens > 0:
        hit_rate = tok["cached"] / prompt_tokens * 100
        if hit_rate < 20:
            findings.append({
                "level": "info",
                "title": f"Prompt 缓存命中率偏低：{hit_rate:.1f}%",
                "detail": (
                    "DeepSeek 等模型对「稳定前缀」有上下文缓存优惠。"
                    "建议把 system prompt、工具定义放在最前面且保持稳定，"
                    "把动态内容（用户输入、召回记忆）放在后面。"
                ),
            })
        else:
            findings.append({
                "level": "good",
                "title": f"Prompt 缓存命中率良好：{hit_rate:.1f}%",
                "detail": "说明提示词结构稳定，缓存策略生效，这部分 token 有折扣。",
            })

    # 4) Token 大户
    if tokens:
        top = tokens[0]
        total_all = sum(t["total"] for t in tokens) or 1
        share = top["total"] / total_all * 100
        if share > 40:
            findings.append({
                "level": "warning",
                "title": f"Token 消耗集中在 {top['name']}（占 {share:.0f}%）",
                "detail": (
                    f"该节点共 {top['calls']} 次调用、{top['total']} tokens。"
                    "若它是记忆提取（memorize）这类旁路节点，可考虑降低触发频率或换更小的模型。"
                ),
            })

    # 5) 业务分数
    score_map = {s["name"]: s for s in scores}
    if "request_success" in score_map:
        s = score_map["request_success"]
        rate = s["avg"] * 100
        findings.append({
            "level": "good" if rate >= 95 else ("warning" if rate >= 90 else "critical"),
            "title": f"请求成功率：{rate:.1f}%",
            "detail": f"基于 {s['samples']} 条 request_success 分数统计。",
        })
    if "recall_count" in score_map:
        s = score_map["recall_count"]
        if s["avg"] < 0.5:
            findings.append({
                "level": "info",
                "title": f"平均召回记忆数：{s['avg']:.2f} 条",
                "detail": (
                    "召回偏低。可能是新用户还没有长期记忆，也可能是向量检索阈值过严。"
                    "可先多发几轮对话积累记忆，再观察该指标是否上升。"
                ),
            })

    # 6) LLM-as-judge 评分（由 scripts/judge.py 写入）
    judge_dims = {
        "judge_relevance": ("回答相关性", "答非所问的比例偏高，建议检查 system prompt 与工具描述。"),
        "judge_groundedness": ("回答依据性", "模型编造内容较多，建议在 prompt 中强调「只依据提供的上下文作答」。"),
        "judge_helpfulness": ("回答有用性", "回答偏泛，建议补充具体步骤或示例。"),
    }
    judge_found = False
    for key, (label, advice) in judge_dims.items():
        s = score_map.get(key)
        if not s:
            continue
        judge_found = True
        avg = s["avg"]
        if avg < 0.6:
            findings.append({
                "level": "warning",
                "title": f"LLM 评审 · {label}偏低：{avg:.2f}",
                "detail": f"基于 {s['samples']} 条 LLM 打分。{advice}",
            })
        else:
            findings.append({
                "level": "good",
                "title": f"LLM 评审 · {label}良好：{avg:.2f}",
                "detail": f"基于 {s['samples']} 条 LLM 打分。",
            })
    if not judge_found:
        findings.append({
            "level": "info",
            "title": "尚未运行 LLM 自动评分",
            "detail": "执行 `uv run python scripts/judge.py` 可让大模型按相关性/依据性/有用性给最近对话打分。",
        })

    if not findings:
        findings.append({
            "level": "info",
            "title": "暂无足够数据",
            "detail": "先在 agent-review 里发起几次对话，再生成报告。",
        })
    return findings


# ---------------------------------------------------------------------------
# 对外入口
# ---------------------------------------------------------------------------
def generate_report(hours: int = 24) -> dict[str, Any]:
    """生成完整报告。前端每次点击「生成报告」调用一次。"""
    hours = max(1, min(int(hours), 24 * 30))

    ov = overview(hours)
    latency = latency_breakdown(hours)
    tokens = token_breakdown(hours)
    scores = score_summary(hours)
    traces = recent_traces(hours)

    return {
        "generated_at": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
        "window_hours": hours,
        "window_label": f"最近 {hours} 小时",
        "overview": ov,
        "latency": latency,
        "tokens": tokens,
        "scores": scores,
        "traces": traces,
        "diagnoses": build_diagnoses(ov, latency, tokens, scores),
        "definitions": {
            "trace": "一次用户请求的完整执行链路，包含多个 span。",
            "span": "链路中的一个步骤，例如 recall（检索记忆）、ChatOpenAI（调用大模型）。",
            "p50 / p95": "50% / 95% 的请求耗时低于该值。P95 比平均值更能反映「最慢的那批用户」。",
            "token": "大模型计费单位。输入、输出、缓存命中、推理 token 分开统计。",
            "缓存命中": "相同前缀的 prompt 被模型缓存，这部分 token 有折扣，命中率越高越省钱。",
            "cost": "金额按 DeepSeek 官方价（人民币/百万 token）× 汇率换算为美元。"
                    "系统会按北京时间自动判定高峰/空闲时段并套用对应价格（空闲约为高峰的一半）。",
        },
    }
