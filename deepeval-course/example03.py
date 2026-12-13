"""
example03 - 

Author: 骆昊
Version: 0.0.1
"""
from deepeval.metrics import HallucinationMetric
from deepeval.test_case import LLMTestCase

metric = HallucinationMetric(
    threshold=0.5,
    include_reason=True
)

test_case = LLMTestCase(
    input="VPN 申请需要多久？",
    actual_output=(
        "VPN 申请通常会在 30 分钟内完成。"
    ),
    context=[
        "VPN 申请需要直属主管审批。",
        "审批通过后由 IT 运维部门开通。",
        "制度中没有规定具体开通时间。"
    ]
)

metric.measure(test_case)
print(metric.score)
print(metric.reason)
