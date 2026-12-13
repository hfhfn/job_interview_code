"""
agent - 

Author: 骆昊
Version: 0.0.1
"""
import asyncio
from dataclasses import dataclass

import httpx2

from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from auth import issue_user_token

MCP_URL = "http://127.0.0.1:18100/mcp"


@dataclass
class AgentTurn:
    user_name: str
    token: str
    prompt: str
    approval_ticket: str | None = None


def plan_tool_call(prompt: str) -> tuple[str, dict]:
    if "审计" in prompt:
        return "read_auth_audit", {"day": "2026-12-10"}
    if "扩容" in prompt or "副本" in prompt:
        return "scale_deployment", {"deployment": "order-service", "replicas": 6}
    return "get_pod_status", {"namespace": "prod-core"}


async def run_agent_turn(turn: AgentTurn) -> str:
    tool_name, arguments = plan_tool_call(turn.prompt)

    headers = {"Authorization": f"Bearer {turn.token}"}
    if turn.approval_ticket:
        headers["X-Approval-Ticket"] = turn.approval_ticket

    async with httpx2.AsyncClient(headers=headers, timeout=15.0) as http_client:
        transport = streamable_http_client(MCP_URL, http_client=http_client)
        async with Client(transport) as client:
            result = await client.call_tool(tool_name, arguments)

    observation = ""
    if result.content:
        first_block = result.content[0]
        observation = getattr(first_block, "text", str(first_block))

    if observation.startswith("[认证失败]"):
        return f"Agent 回复（{turn.user_name}）：认证失败。{observation}"

    if observation.startswith("[拒绝执行]"):
        return f"Agent 回复（{turn.user_name}）：拒绝执行。{observation}"

    if observation.startswith("[权限拦截]"):
        return f"Agent 回复（{turn.user_name}）：无权执行该工具。{observation}"

    if observation.startswith("[需要人工审批]"):
        return f"Agent 回复（{turn.user_name}）：需走审批流程。{observation}"

    return f"Agent 回复（{turn.user_name}）：执行成功。{observation}"


async def main() -> None:
    xiaowang_token = issue_user_token(1, "小王")
    laozhang_token = issue_user_token(2, "老张")

    cases = [
        AgentTurn("小王", xiaowang_token, "帮我看下核心服务的 Pod 状态"),
        AgentTurn("小王", xiaowang_token, "帮我查一下今天的登录安全审计"),
        AgentTurn("老张", laozhang_token, "帮我查一下今天的登录安全审计"),
        AgentTurn("老张", laozhang_token, "把 order-service 副本扩容到 6 个"),
        AgentTurn("老张", laozhang_token, "把 order-service 副本扩容到 6 个", approval_ticket="APPROVED-2026"),
    ]

    for case in cases:
        reply = await run_agent_turn(case)
        print(f"\n用户[{case.user_name}]: {case.prompt}")
        print(reply)


if __name__ == "__main__":
    asyncio.run(main())
