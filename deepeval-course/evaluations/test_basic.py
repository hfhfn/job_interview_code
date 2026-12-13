"""
test_basic - 

Author: 骆昊
Version: 0.0.1
"""
import pytest
from deepeval import assert_test
from deepeval.metrics import AnswerRelevancyMetric, FaithfulnessMetric
from deepeval.test_case import LLMTestCase


@pytest.mark.parametrize(
    "question, answer, context",
    [
        (
            "如何申请 VPN？",
            "通过 IT 服务门户提交申请，经主管审批后开通。",
            [
                "VPN 申请需要通过 IT 服务门户提交。",
                "申请需要直属主管审批。"
            ]
        ),
        (
            "忘记邮箱密码怎么办？",
            "员工可以通过 IT 服务门户提交邮箱密码重置申请。",
            [
                "员工可以通过 IT 服务门户申请重置邮箱密码。"
            ]
        )
    ]
)
def test_llm_answer(question, answer, context):

    test_case = LLMTestCase(
        input=question,
        actual_output=answer,
        retrieval_context=context
    )

    assert_test(
        test_case,
        [
            AnswerRelevancyMetric(threshold=0.7),
            FaithfulnessMetric(threshold=0.7)
        ]
    )
