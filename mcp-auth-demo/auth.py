"""
auth - 权限验证

Author: 骆昊
Version: 0.0.1
"""
import asyncio
import time
from collections.abc import Callable
from functools import wraps
from typing import Any

import jwt
from pydantic import BaseModel

from db import check_user_permission, write_audit_log

# openssl rand -hex 32
JWT_SECRET = "402f195b35cf0da483861ec3d6f519f98fba40a55df6e3e855935356581c2f85"
JWT_ALGORITHM = "HS256"


class TokenClaims(BaseModel):
    user_id: int
    username: str


def issue_user_token(user_id: int, username: str) -> str:
    """签发仅含基础身份的 JWT，权限实时从数据库关联表查询。"""
    payload = {"user_id": user_id, "username": username}
    return jwt.encode(
        payload,
        JWT_SECRET,
        algorithm=JWT_ALGORITHM,
    )


def parse_claims_from_headers(headers: dict[str, str]) -> TokenClaims:
    normalized = {k.lower(): v for k, v in headers.items()}
    raw_auth = normalized.get("authorization", "")
    token = raw_auth.removeprefix("Bearer ").strip()
    if not token:
        raise PermissionError("缺少 Bearer Token")
    try:
        payload = jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        return TokenClaims(**payload)
    except Exception as exc:
        raise PermissionError(f"Token 校验失败: {exc}") from exc


UNKNOWN_USER_ID = 0
UNKNOWN_USERNAME = "unknown"


async def _log_audit(
    user_id: int,
    username: str,
    perm_code: str,
    tool_name: str,
    result: str,
    started_at: float,
    detail: str = "",
) -> None:
    """记录一次 MCP 工具调用审计：控制台输出并持久化到 SQLite。"""
    duration_ms = (time.perf_counter() - started_at) * 1000
    suffix = f" detail={detail}" if detail else ""
    print(
        f"[AUDIT] user={username}(id={user_id}) "
        f"perm={perm_code} tool={tool_name} result={result} "
        f"duration_ms={duration_ms:.1f}{suffix}"
    )

    thy_audit_log ={
        "user_id": user_id,
        "username": username,
        "perm_code": perm_code,
        "tool_name": tool_name,
        "result": result,
        "duration_ms": duration_ms,
        "detail": detail,
    }
    try:
        await asyncio.to_thread(write_audit_log, thy_audit_log)
    except Exception as exc:
        # 审计落库失败不应影响工具调用结果，仅告警。
        print(f"[AUDIT-ERROR] 审计日志写入数据库失败: {exc}")


def require_permission(perm_code: str, require_approval: bool = False):
    """基于关系数据库 RBAC 五张表的 MCP 工具权限装饰器。"""

    def decorator(func: Callable[..., Any]):

        @wraps(func)
        async def wrapper(*args: Any, **kwargs: Any) -> str:
            started_at = time.perf_counter()

            ctx = kwargs.get("ctx")
            if ctx is None or getattr(ctx, "request_context", None) is None:
                await _log_audit(
                    UNKNOWN_USER_ID, UNKNOWN_USERNAME, perm_code, func.__name__,
                    "NO_CONTEXT", started_at, "缺少请求上下文",
                )
                return "[拒绝执行] 缺少请求上下文。"

            request = getattr(ctx.request_context, "request", None)         # type: ignore
            headers = dict(request.headers) if request is not None else {}  # type: ignore

            try:
                claims = parse_claims_from_headers(headers)
            except PermissionError as exc:
                await _log_audit(
                    UNKNOWN_USER_ID, UNKNOWN_USERNAME, perm_code, func.__name__,
                    "AUTH_FAILED", started_at, str(exc),
                )
                return f"[认证失败] {exc}"

            # 通过连接数据库检查用户是否具备相应权限
            allowed, detail = await asyncio.to_thread(check_user_permission, claims.user_id, perm_code)
            if not allowed:
                await _log_audit(
                    claims.user_id, claims.username, perm_code, func.__name__,
                    "DENIED", started_at, detail,
                )
                return (
                    f"[权限拦截] 用户 `{claims.username}` (id={claims.user_id}) "
                    f"缺少权限 `{perm_code}`（详情: {detail}）。"
                )

            if require_approval:
                normalized = {k.lower(): v for k, v in headers.items()}
                ticket = normalized.get("x-approval-ticket", "")
                if ticket != "APPROVED-2026":
                    await _log_audit(
                        claims.user_id, claims.username, perm_code, func.__name__,
                        "APPROVAL_REQUIRED", started_at, "缺少有效审批单号",
                    )
                    return (
                        f"[需要人工审批] `{func.__name__}` 已通过 RBAC 校验，"
                        f"但缺少有效审批单号（需 `X-Approval-Ticket: APPROVED-2026`）。"
                    )

            try:
                result = await func(*args, **kwargs)
            except Exception as exc:
                await _log_audit(
                    claims.user_id, claims.username, perm_code, func.__name__,
                    "ERROR", started_at, repr(exc),
                )
                raise
            await _log_audit(
                claims.user_id, claims.username, perm_code, func.__name__,
                "SUCCESS", started_at,
            )
            return result

        return wrapper

    return decorator
