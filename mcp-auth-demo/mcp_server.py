"""
mcp_server - 

Author: 骆昊
Version: 0.0.1
"""
from mcp.server.mcpserver import Context, MCPServer

from auth import require_permission
from web_ui import register_web_routes

mcp = MCPServer("ITOps-MCP2-RBAC-DB-Server")

# 注册演示页面与辅助 API（/、/api/users、/api/audit、/api/run）
register_web_routes(mcp)


@mcp.tool()
@require_permission(perm_code="mcp:tool:get_pod_status:read")
async def get_pod_status(namespace: str, ctx: Context) -> str:
    """查询指定命名空间的 Pod 运行状态。"""
    return f"[{namespace}] api-gateway: 3/3 Ready, worker: 2/2 Ready"


@mcp.tool()
@require_permission(perm_code="mcp:tool:read_auth_audit:read")
async def read_auth_audit(day: str, ctx: Context) -> str:
    """读取认证安全审计日志。"""
    return f"[{day}] 登录成功 128 次，拦截高频异常探测 IP 3 个。"


@mcp.tool()
@require_permission(
    perm_code="mcp:tool:scale_deployment:execute",
    require_approval=True,
)
async def scale_deployment(deployment: str, replicas: int, ctx: Context) -> str:
    """调整生产 Deployment 副本数。"""
    return f"生产环境 `{deployment}` 副本数已调整为 {replicas}。"


if __name__ == "__main__":
    # 18100：避开 8000/8080 等常用端口（agent-review 使用 18080）
    mcp.run(transport="streamable-http", host="127.0.0.1", port=18100)
