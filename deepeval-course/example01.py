"""
example01 - 

Author: 骆昊
Version: 0.0.1
"""
from deepeval.metrics import AnswerRelevancyMetric
from deepeval.test_case import LLMTestCase
from dotenv import load_dotenv

load_dotenv(override=True)

test_case = LLMTestCase(
    input="公司员工如何申请 VPN？",
    actual_output=(
        "员工需要登录 IT 服务门户，"
        "提交 VPN 权限申请，经主管审批后开通。"
    ),
    expected_output=(
        "员工需要通过 IT 服务门户提交 VPN 申请，"
        "直属主管审批后由 IT 部门开通。"
    ),
    context=[
        "员工通过 IT 服务门户提交 VPN 权限申请。",
        "VPN 申请需要直属主管审批。",
        "审批通过后由 IT 运维部门开通 VPN 权限。"
    ],
    retrieval_context=[
        "员工通过 IT 服务门户提交 VPN 权限申请。",
        "VPN 申请需要直属主管审批。"
    ]
)

metric = AnswerRelevancyMetric(
    threshold=0.7,
    include_reason=True
)

metric.measure(test_case)

print("Score:", metric.score)
print("Reason:", metric.reason)
print("Success:", metric.is_successful())
