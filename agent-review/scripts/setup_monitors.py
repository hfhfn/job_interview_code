"""
setup_monitors - 为 agent-review 创建 Langfuse 告警规则（Monitors）

背景：
    Langfuse 4.x 的 Monitors 只有 UI（tRPC）入口，没有公开 REST API。
    因此本脚本直接写入 Langfuse 的 PostgreSQL 表 `monitors`。

    生产环境更推荐在 UI 里配置（Dashboards → Monitors），或调用内部 tRPC 接口；
    直接写库仅适用于自托管的演示 / 学习环境。

创建的三条规则：
    1. P95 延迟过高      : 最近 1 小时 observation latency p95 > 8s
    2. 请求失败率过高    : 最近 1 小时 request_success 均值 < 0.9（即失败率 > 10%）
    3. 工具调用异常偏多  : 最近 1 小时 has_tool_call 均值 > 0.8（工具调用占比异常，可能是死循环）

用法：
    uv run python scripts/setup_monitors.py            # 创建/更新规则
    uv run python scripts/setup_monitors.py --list     # 查看当前规则
    uv run python scripts/setup_monitors.py --delete   # 删除本脚本创建的规则

说明：
    - 告警通知需要先在 Langfuse UI 配置 Webhook（Settings → Integrations），
      本脚本只创建规则本身。
    - 幂等：按 name 去重，重复执行只会更新阈值。
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import uuid

# Windows 控制台默认 GBK，避免中文/符号输出报错
if sys.platform == "win32":
    for _stream in (sys.stdout, sys.stderr):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

PROJECT_ID = os.getenv("LANGFUSE_PROJECT_ID", "agent-review-project")
PG_CONTAINER = os.getenv("LANGFUSE_PG_CONTAINER", "agent_postgres")
PG_DB = os.getenv("LANGFUSE_PG_DB", "langfuse_v4")
PG_USER = os.getenv("LANGFUSE_PG_USER", "postgres")

MINUTE_MS = 60 * 1000
HOUR_MS = 60 * MINUTE_MS


def _run_sql(sql: str, single: bool = False) -> str:
    """在 Langfuse 的 PostgreSQL 容器中执行 SQL，返回文本输出。"""
    cmd = [
        "docker", "exec", "-i", PG_CONTAINER,
        "psql", "-U", PG_USER, "-d", PG_DB,
        "-v", "ON_ERROR_STOP=1",
        "-tA" if single else "-A",
        "-F", "\t",
        "-c", sql,
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8")
    if proc.returncode != 0:
        raise RuntimeError(f"SQL 执行失败：{proc.stderr.strip()}")
    return proc.stdout.strip()


def _metric(agg: str, measure: str) -> str:
    # 注意：worker 端的 zod schema 要求字段名是 aggregation（不是 agg），
    # 写错会导致 monitor-job 以 ZodError 失败。
    return json.dumps({"aggregation": agg, "measure": measure})


def _filters(*items: dict) -> str:
    return json.dumps(list(items))


def _sql_literal(value: str) -> str:
    """安全地把 Python 字符串转成 SQL 字面量。"""
    return "'" + value.replace("'", "''") + "'"


# ---------------------------------------------------------------------------
# 告警规则定义
# ---------------------------------------------------------------------------
MONITORS = [
    {
        "name": "P95 延迟过高（>8s）",
        "desc": "最近 1 小时 observation 延迟 p95 超过 8 秒，通常是 LLM 或向量检索变慢。",
        "view": "OBSERVATIONS",
        "metric": _metric("p95", "latency"),
        "filters": _filters(),
        "window_ms": HOUR_MS,
        "cadence_ms": 5 * MINUTE_MS,
        "operator": "GT",
        "alert": 8.0,        # 秒
        "warning": 5.0,
        "severity": "ALERT",
        "no_data": json.dumps({"mode": "SUBSTITUTE_ZERO"}),
        "renotify": json.dumps({"mode": "EVERY", "intervalMinutes": 30}),
        "tags": ["agent-review", "latency"],
    },
    {
        "name": "请求失败率过高（>10%）",
        "desc": "最近 1 小时 request_success 平均分低于 0.9，即失败率超过 10%。",
        "view": "SCORES_BOOLEAN",
        "metric": _metric("avg", "value"),
        "filters": _filters({"column": "name", "type": "stringOptions",
                             "operator": "any of", "value": ["request_success"]}),
        "window_ms": HOUR_MS,
        "cadence_ms": 5 * MINUTE_MS,
        "operator": "LT",
        "alert": 0.9,
        "warning": 0.95,
        "severity": "ALERT",
        "no_data": json.dumps({"mode": "SUBSTITUTE_ZERO"}),
        "renotify": json.dumps({"mode": "EVERY", "intervalMinutes": 30}),
        "tags": ["agent-review", "error-rate"],
    },
    {
        "name": "工具调用占比异常（>80%）",
        "desc": "最近 1 小时 has_tool_call 平均分高于 0.8，可能陷入工具调用死循环。",
        "view": "SCORES_BOOLEAN",
        "metric": _metric("avg", "value"),
        "filters": _filters({"column": "name", "type": "stringOptions",
                             "operator": "any of", "value": ["has_tool_call"]}),
        "window_ms": HOUR_MS,
        "cadence_ms": 5 * MINUTE_MS,
        "operator": "GT",
        "alert": 0.8,
        "warning": 0.7,
        "severity": "WARNING",
        "no_data": json.dumps({"mode": "SUBSTITUTE_ZERO"}),
        "renotify": json.dumps({"mode": "EVERY", "intervalMinutes": 30}),
        "tags": ["agent-review", "tool-loop"],
    },
]


def upsert_monitor(m: dict) -> str:
    """按 name 幂等写入一条 Monitor，返回 id。"""
    name = _sql_literal(m["name"])
    existing = _run_sql(
        f"SELECT id FROM monitors WHERE project_id = {_sql_literal(PROJECT_ID)} "
        f"AND name = {name}",
        single=True,
    )

    if existing:
        monitor_id = existing.splitlines()[0]
        _run_sql(f"""
            UPDATE monitors SET
                metric = {_sql_literal(m['metric'])}::jsonb,
                filters = {_sql_literal(m['filters'])}::jsonb,
                window_ms = {m['window_ms']},
                cadence_ms = {m['cadence_ms']},
                threshold_operator = {_sql_literal(m['operator'])}::"MonitorThresholdOperator",
                alert_threshold = {m['alert']},
                warning_threshold = {m['warning']},
                severity = {_sql_literal(m['severity'])}::"MonitorSeverity",
                no_data = {_sql_literal(m['no_data'])}::jsonb,
                renotify = {_sql_literal(m['renotify'])}::jsonb,
                tags = ARRAY[{", ".join(_sql_literal(t) for t in m['tags'])}],
                status = 'ACTIVE'::"MonitorStatus",
                updated_at = now()
            WHERE id = {_sql_literal(monitor_id)}
        """)
        return monitor_id

    monitor_id = "mon_" + uuid.uuid4().hex[:24]
    _run_sql(f"""
        INSERT INTO monitors (
            id, created_at, updated_at, project_id, view, filters, metric,
            window_ms, cadence_ms, threshold_operator, alert_threshold,
            warning_threshold, severity, severity_changed_at, no_data, renotify,
            status, scheduler_batch_id, name, tags
        ) VALUES (
            {_sql_literal(monitor_id)}, now(), now(), {_sql_literal(PROJECT_ID)},
            {_sql_literal(m['view'])}::"MonitorView",
            {_sql_literal(m['filters'])}::jsonb,
            {_sql_literal(m['metric'])}::jsonb,
            {m['window_ms']}, {m['cadence_ms']},
            {_sql_literal(m['operator'])}::"MonitorThresholdOperator",
            {m['alert']}, {m['warning']},
            {_sql_literal(m['severity'])}::"MonitorSeverity", now(),
            {_sql_literal(m['no_data'])}::jsonb,
            {_sql_literal(m['renotify'])}::jsonb,
            'ACTIVE'::"MonitorStatus", 0,
            {name},
            ARRAY[{", ".join(_sql_literal(t) for t in m['tags'])}]
        )
    """)
    return monitor_id


def list_monitors() -> None:
    out = _run_sql(f"""
        SELECT name, status, metric->>'agg' AS agg, metric->>'measure' AS measure,
               threshold_operator, alert_threshold, severity
          FROM monitors
         WHERE project_id = {_sql_literal(PROJECT_ID)}
         ORDER BY name
    """)
    if not out:
        print("（当前没有任何 Monitor）")
        return
    print(f"{'名称':<28} {'状态':<8} {'聚合':<6} {'指标':<12} {'条件':<5} {'阈值':<6} 严重级别")
    print("-" * 90)
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) >= 7:
            print(f"{parts[0]:<28} {parts[1]:<8} {parts[2]:<6} {parts[3]:<12} "
                  f"{parts[4]:<5} {parts[5]:<6} {parts[6]}")


def delete_monitors() -> None:
    names = ", ".join(_sql_literal(m["name"]) for m in MONITORS)
    _run_sql(f"DELETE FROM monitors WHERE project_id = {_sql_literal(PROJECT_ID)} "
             f"AND name IN ({names})")
    print("已删除本脚本创建的 Monitor 规则。")


def main() -> int:
    parser = argparse.ArgumentParser(description="创建/查看 Langfuse 告警规则")
    parser.add_argument("--list", action="store_true", help="只查看当前规则")
    parser.add_argument("--delete", action="store_true", help="删除本脚本创建的规则")
    args = parser.parse_args()

    try:
        if args.list:
            list_monitors()
            return 0
        if args.delete:
            delete_monitors()
            return 0

        print(f"目标项目：{PROJECT_ID}")
        for m in MONITORS:
            monitor_id = upsert_monitor(m)
            print(f"  ✓ {m['name']}  →  {monitor_id}")
        print("\n当前规则：")
        list_monitors()
        print("\n提示：告警通知需先在 Langfuse UI 的 Settings → Integrations 配置 Webhook。")
        return 0
    except Exception as exc:
        print(f"失败：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
