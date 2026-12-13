"""
dashboard - DeepEval 评测结果看板

用法：
    uv run python dashboard.py            # 跑一遍评测并启动看板（http://127.0.0.1:18200）
    uv run python dashboard.py --no-run   # 只启动看板，读取已有的 reports/result.json

评测走 DeepSeek（.env 中的 DEEPSEEK_*），数据集为 datasets/rag_eval_dataset.csv，
指标与 evaluations/test_rag.py 保持一致。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import threading
from datetime import datetime
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

# Windows 控制台默认 GBK，deepeval/rich 输出含 emoji 与特殊符号，强制 UTF-8
if sys.platform == "win32":
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

PROJECT_ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(PROJECT_ROOT))

from dotenv import load_dotenv

load_dotenv(PROJECT_ROOT / ".env", override=True)

REPORT_DIR = PROJECT_ROOT / "reports"
RESULT_FILE = REPORT_DIR / "result.json"
WEB_DIR = PROJECT_ROOT / "web"
PORT = 18200


def _metrics():
    from deepeval.metrics import (
        AnswerRelevancyMetric,
        ContextualPrecisionMetric,
        ContextualRelevancyMetric,
        ContextualRecallMetric,
        FaithfulnessMetric,
    )

    return [
        AnswerRelevancyMetric(threshold=0.7, include_reason=True),
        FaithfulnessMetric(threshold=0.8, include_reason=True),
        ContextualRelevancyMetric(threshold=0.7, include_reason=True),
        ContextualPrecisionMetric(threshold=0.7, include_reason=True),
        ContextualRecallMetric(threshold=0.7, include_reason=True),
    ]


def _load_rows() -> list[dict]:
    import pandas as pd

    return pd.read_csv(PROJECT_ROOT / "datasets/rag_eval_dataset.csv").to_dict("records")


def run_evaluation() -> dict:
    from deepeval import evaluate
    from deepeval.evaluate.configs import CacheConfig, DisplayConfig
    from deepeval.test_case import LLMTestCase

    from app.rag import rag_pipeline

    rows = _load_rows()
    cases: list[LLMTestCase] = []
    meta: list[dict] = []

    for row in rows:
        answer, contexts = rag_pipeline(row["input"])
        cases.append(
            LLMTestCase(
                input=row["input"],
                actual_output=answer,
                expected_output=row["expected_output"],
                context=[row["context"]],
                retrieval_context=contexts,
            )
        )
        meta.append(row)

    result = evaluate(
        test_cases=cases,
        metrics=_metrics(),
        display_config=DisplayConfig(print_results=False, show_indicator=False, inspect_after_run=False),
        # 不依赖本地缓存的 test run，避免缓存状态缺失导致失败
        cache_config=CacheConfig(write_cache=False, use_cache=False),
    )

    # evaluate() 内部会对结果排序，test_results 的顺序与输入不一定一致，
    # 因此按 input 文本匹配回原始行，避免 ID/分类与问题错位。
    row_by_input = {row["input"]: row for row in meta}

    records = []
    for idx, tr in enumerate(result.test_results):
        row = row_by_input.get(tr.input) or (meta[idx] if idx < len(meta) else {})
        records.append(
            {
                "id": row.get("id", f"#{idx + 1}"),
                "category": row.get("category", ""),
                "difficulty": row.get("difficulty", ""),
                "input": tr.input,
                "actual_output": tr.actual_output,
                "expected_output": tr.expected_output,
                "retrieval_context": tr.retrieval_context or [],
                "success": bool(tr.success),
                "metrics": [
                    {
                        "name": md.name,
                        "score": md.score,
                        "threshold": md.threshold,
                        "success": md.success,
                        "reason": md.reason,
                        "error": md.error,
                    }
                    for md in (tr.metrics_data or [])
                ],
            }
        )

    payload = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "model": "deepseek-flash",
        "total": len(records),
        "passed": sum(1 for r in records if r["success"]),
        "records": records,
    }
    REPORT_DIR.mkdir(exist_ok=True)
    RESULT_FILE.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[dashboard] 评测完成：{payload['passed']}/{payload['total']} 通过 -> {RESULT_FILE}")
    return payload


class Handler(SimpleHTTPRequestHandler):
    """静态页面 + /api/result 数据接口。"""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(WEB_DIR), **kwargs)

    def do_GET(self):  # noqa: N802
        if self.path.split("?")[0] == "/api/result":
            if RESULT_FILE.exists():
                body = RESULT_FILE.read_bytes()
            else:
                body = json.dumps({"error": "尚未生成评测结果，请先运行评测"}, ensure_ascii=False).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        super().do_GET()

    def log_message(self, fmt, *args):  # 静默访问日志
        pass


def serve() -> None:
    server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    print(f"[dashboard] 看板地址：http://127.0.0.1:{PORT}/")
    server.serve_forever()


def main() -> None:
    parser = argparse.ArgumentParser(description="DeepEval 评测结果看板")
    parser.add_argument("--no-run", action="store_true", help="跳过评测，直接启动看板")
    parser.add_argument("--run-only", action="store_true", help="只跑评测，不启动看板")
    args = parser.parse_args()

    if not args.no_run:
        run_evaluation()

    if not args.run_only:
        serve()


if __name__ == "__main__":
    main()
