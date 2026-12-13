"""
test_agent -
"""
import sys
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))
load_dotenv(PROJECT_ROOT / ".env", override=True)

import pytest
from deepeval import assert_test
from deepeval.dataset import EvaluationDataset, Golden
from deepeval.metrics import TaskCompletionMetric
from deepeval.utils import set_is_running_deepeval

from app.agent import agent_workflow

GOLDENS = [
    Golden(
        input=(
            "查询员工张三的VPN权限，"
            "如果没有权限则创建申请工单。"
        )
    )
]


def build_metric() -> TaskCompletionMetric:
    return TaskCompletionMetric(
        threshold=0.8,
        include_reason=True
    )


@pytest.mark.llm
@pytest.mark.parametrize(
    "golden",
    GOLDENS,
    ids=[f"golden_{i}" for i in range(len(GOLDENS))]
)
def test_agent_workflow(golden: Golden):
    # 仅在本测试执行期间开启 deepeval trace 捕获，避免污染其他测试模块
    set_is_running_deepeval(True)
    try:
        # 先执行 agent，deepeval 插件会捕获其 trace，再基于 trace 评估任务完成度
        agent_workflow(golden.input)
        assert_test(golden=golden, metrics=[build_metric()])
    finally:
        set_is_running_deepeval(False)


def main():
    # 脚本模式：直接打印评估报告
    dataset = EvaluationDataset(goldens=GOLDENS)
    metric = build_metric()
    for golden in dataset.evals_iterator(metrics=[metric]):
        agent_workflow(golden.input)


if __name__ == "__main__":
    main()
