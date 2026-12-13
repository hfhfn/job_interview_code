"""
test_rag
"""
import sys
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))
load_dotenv(PROJECT_ROOT / ".env", override=True)

import pandas as pd
import pytest
from deepeval import assert_test, evaluate
from deepeval.metrics import (
    AnswerRelevancyMetric,
    FaithfulnessMetric,
    ContextualRelevancyMetric,
    ContextualPrecisionMetric,
    ContextualRecallMetric
)
from deepeval.test_case import LLMTestCase

from app.rag import rag_pipeline


def load_dataset() -> list[dict]:
    return pd.read_csv(PROJECT_ROOT / "datasets/rag_eval_dataset.csv").to_dict("records")


def make_test_case(row: dict) -> LLMTestCase:
    actual_output, retrieval_context = rag_pipeline(row["input"])
    return LLMTestCase(
        input=row["input"],
        actual_output=actual_output,
        expected_output=row["expected_output"],
        context=[row["context"]],
        retrieval_context=retrieval_context
    )


def build_test_cases() -> list[LLMTestCase]:
    return [make_test_case(row) for row in load_dataset()]


def build_metrics() -> list:
    return [
        AnswerRelevancyMetric(threshold=0.7),
        FaithfulnessMetric(threshold=0.8),
        ContextualRelevancyMetric(threshold=0.7),
        ContextualPrecisionMetric(threshold=0.7),
        ContextualRecallMetric(threshold=0.7)
    ]


@pytest.mark.llm
@pytest.mark.parametrize(
    "row",
    load_dataset(),
    ids=lambda row: row["id"]
)
def test_rag_case(row: dict):
    assert_test(make_test_case(row), build_metrics())


def test_retrieval_smoke():
    """不调用大模型的确定性冒烟测试：验证 RAG 检索链路能返回上下文。"""
    answer, contexts = rag_pipeline("公司员工如何申请VPN？")
    assert contexts, "VPN 问题应能检索到上下文"
    assert "IT 服务门户" in answer, "回答应包含知识库内容"


def main():
    evaluate(test_cases=build_test_cases(), metrics=build_metrics())


if __name__ == "__main__":
    main()
