"""
web_ui - MCP 权限验证演示的 Web 控制台

在 MCP Server 同端口（18100）上暴露：
  GET  /            -> 演示页面
  GET  /api/users   -> 演示用户与角色
  GET  /api/audit   -> 最近审计日志
  POST /api/run     -> 以指定用户身份调用一次 MCP 工具，返回完整鉴权链路
"""
import asyncio
import json
import time

import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse

from auth import issue_user_token
from db import get_connection, check_user_permission

MCP_SELF_URL = "http://127.0.0.1:18100/mcp"
WEB_DIR = __import__("pathlib").Path(__file__).with_name("web")

# 每个工具所需的权限码与是否强制审批，与 mcp_server.py 的装饰器保持一致
TOOL_RULES = {
    "get_pod_status": {"perm": "mcp:tool:get_pod_status:read", "approval": False},
    "read_auth_audit": {"perm": "mcp:tool:read_auth_audit:read", "approval": False},
    "scale_deployment": {"perm": "mcp:tool:scale_deployment:execute", "approval": True},
}

APPROVAL_TICKET = "APPROVED-2026"

DEMO_USERS = [
    {"id": 1, "username": "xiaowang", "display": "小王", "role": "employee", "role_name": "普通研发/员工"},
    {"id": 2, "username": "laozhang", "display": "老张", "role": "ops_admin", "role_name": "运维管理员"},
]

DEMO_SCENARIOS = [
    {"id": 1, "label": "查看 Pod 状态", "tool": "get_pod_status",
     "args": {"namespace": "prod-core"}, "approval": None,
     "expect": "小王、老张均可成功", "desc": "两人都具备只读权限"},
    {"id": 2, "label": "查询安全审计", "tool": "read_auth_audit",
     "args": {"day": "2026-12-10"}, "approval": None,
     "expect": "小王被拦截 / 老张成功", "desc": "审计日志仅运维管理员可读"},
    {"id": 3, "label": "扩容生产副本（无审批单）", "tool": "scale_deployment",
     "args": {"deployment": "order-service", "replicas": 6}, "approval": None,
     "expect": "小王权限拦截 / 老张待审批", "desc": "小王无执行权限；老张需审批单"},
    {"id": 4, "label": "扩容生产副本（带审批单）", "tool": "scale_deployment",
     "args": {"deployment": "order-service", "replicas": 6}, "approval": "APPROVED-2026",
     "expect": "小王权限拦截 / 老张成功", "desc": "审批单只在通过 RBAC 后才生效"},
]


def register_web_routes(mcp_server) -> None:
    """把演示页面与辅助 API 注册到 MCP Server 的 Starlette 应用上。"""

    @mcp_server.custom_route("/", methods=["GET"])
    async def index(_: Request):
        return FileResponse(WEB_DIR / "index.html")

    @mcp_server.custom_route("/api/users", methods=["GET"])
    async def users(_: Request):
        return JSONResponse({"users": DEMO_USERS, "scenarios": DEMO_SCENARIOS})

    @mcp_server.custom_route("/api/audit", methods=["GET"])
    async def audit(_: Request):
        try:
            with get_connection() as conn:
                rows = conn.execute(
                    """
                    SELECT id, user_id, username, perm_code, tool_name, result,
                           duration_ms, detail, created_at
                      FROM audit_logs
                     ORDER BY id DESC
                     LIMIT 30
                    """
                ).fetchall()
            return JSONResponse({"logs": [dict(r) for r in rows]})
        except Exception as exc:
            return JSONResponse({"logs": [], "error": str(exc)})

    @mcp_server.custom_route("/api/run", methods=["POST"])
    async def run(request: Request):
        payload = await request.json()
        user_id = int(payload.get("user_id", 1))
        tool = payload.get("tool")
        args = payload.get("args") or {}
        approval = payload.get("approval") or None

        user = next((u for u in DEMO_USERS if u["id"] == user_id), None)
        if user is None:
            return JSONResponse({"error": "未知用户"}, status_code=400)
        if tool not in {s["tool"] for s in DEMO_SCENARIOS}:
            return JSONResponse({"error": "未知工具"}, status_code=400)

        token = issue_user_token(user_id, user["display"])
        headers = {"Authorization": f"Bearer {token}"}
        if approval:
            headers["X-Approval-Ticket"] = approval

        rule = TOOL_RULES[tool]

        # 真实查询 RBAC：判断该用户对目标工具是否具备权限
        allowed, perm_detail = await asyncio.to_thread(
            check_user_permission, user_id, rule["perm"]
        )
        rbac_step = {
            "name": "RBAC 权限校验",
            "detail": f"{rule['perm']} · 用户={user['display']}(id={user_id})",
            "passed": allowed,
            "result": "通过" if allowed else f"缺少 {rule['perm']}",
            "reason": perm_detail,
        }

        approval_step = None
        # 与 auth.py 保持一致：RBAC 未通过时直接短路，不再进入审批校验
        if rule["approval"] and allowed:
            approval_ok = approval == APPROVAL_TICKET
            approval_step = {
                "name": "高危审批校验",
                "detail": f"X-Approval-Ticket = {approval or '（未携带）'}",
                "passed": approval_ok,
                "result": "审批通过" if approval_ok else "缺少有效审批单号",
                "reason": f"需 {APPROVAL_TICKET}",
            }

        started = time.perf_counter()
        try:
            async with httpx2.AsyncClient(headers=headers, timeout=15.0) as http_client:
                transport = streamable_http_client(MCP_SELF_URL, http_client=http_client)
                async with Client(transport) as client:
                    result = await client.call_tool(tool, args)
            content = ""
            if result.content:
                first = result.content[0]
                content = getattr(first, "text", str(first))
            is_error = bool(getattr(result, "isError", False))
            status = "error" if is_error else _classify(content)
        except Exception as exc:
            content = f"调用异常: {exc}"
            status = "error"

        elapsed_ms = round((time.perf_counter() - started) * 1000, 1)
        return JSONResponse({
            "user": user["display"],
            "user_id": user_id,
            "tool": tool,
            "args": args,
            "approval": approval,
            "status": status,
            "content": content,
            "duration_ms": elapsed_ms,
            "steps": {
                "auth": {
                    "name": "身份认证",
                    "detail": f"Authorization: Bearer <JWT> · user_id={user_id}, username={user['username']}",
                    "passed": True,
                    "result": "认证通过",
                },
                "rbac": rbac_step,
                "approval": approval_step,
            },
        })


def _classify(text: str) -> str:
    if text.startswith("[认证失败]"):
        return "auth_failed"
    if text.startswith("[权限拦截]"):
        return "denied"
    if text.startswith("[需要人工审批]"):
        return "approval_required"
    if text.startswith("[拒绝执行]"):
        return "rejected"
    return "success"
