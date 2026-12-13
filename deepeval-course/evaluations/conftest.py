"""pytest 全局配置。

- 预建 deepeval 本地缓存目录，避免 "Could not update test run on disk" 告警；
- 统一 UTF-8 输出，规避 Windows 控制台 GBK 编码报错；
- 注册 `llm` 标记：调用大模型的评测默认不跑（网络波动 + 结果有随机性），
  需要时显式执行 `uv run pytest -m llm`。
"""
import os
import sys
from pathlib import Path


def pytest_configure(config):
    config.addinivalue_line(
        "markers",
        "llm: 需要调用大模型 API 的评测（默认跳过，可用 -m llm 单独运行）",
    )


if sys.platform == "win32":
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

_cache_dir = Path(os.getenv("DEEPEVAL_CACHE_FOLDER", ".deepeval"))
_cache_dir.mkdir(parents=True, exist_ok=True)
