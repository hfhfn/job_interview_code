"""
rag - 

Author: 骆昊
Version: 0.0.1
"""

KNOWLEDGE_BASE = [
    {
        "id": "vpn_001",
        "content": (
            "员工需要通过 IT 服务门户提交 VPN 权限申请。"
            "VPN 申请需要直属主管审批。"
            "审批通过后由 IT 运维部门开通权限。"
        )
    },

    {
        "id": "email_001",
        "content": (
            "员工忘记邮箱密码时，"
            "可以通过 IT 服务门户提交密码重置申请。"
        )
    },

    {
        "id": "database_001",
        "content": (
            "数据库访问需要提交权限申请，"
            "说明业务用途，并由数据负责人审批。"
        )
    },

    {
        "id": "security_001",
        "content": (
            "员工必须妥善保管个人账号凭据，"
            "禁止共享个人账号和密码。"
        )
    },

    {
        "id": "employee_001",
        "content": (
            "员工离职后，应及时禁用或回收相关账号"
            "以及系统访问权限。"
        )
    }
]


def retrieve(query: str) -> list[str]:
    keywords = {
        "vpn": ["VPN", "vpn", "远程访问"],
        "email": ["邮箱", "密码", "邮件"],
        "database": ["数据库", "生产库", "数据权限"],
        "security": ["账号", "密码", "共享"],
        "employee": ["离职", "账号回收"]
    }

    scores = []
    for item in KNOWLEDGE_BASE:
        content = item["content"]
        score = sum(
            1
            for word_list in keywords.values()
            for word in word_list
            if word in query and word in content
        )
        if score > 0:
            scores.append((score, content))

    scores.sort(key=lambda x: x[0], reverse=True)
    return [item[1] for item in scores[:3]]


def generate_answer(query: str, contexts: list[str]) -> str:
    if not contexts:
        return (
            "当前知识库没有相关信息，"
            "建议咨询 IT 服务部门。"
        )
    return "\n".join(contexts)


def rag_pipeline(query: str):
    contexts = retrieve(query)
    answer = generate_answer(query, contexts)
    return answer, contexts
