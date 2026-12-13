"""
db - 

Author: 骆昊
Version: 0.0.1
"""
import sqlite3
from pathlib import Path

DB_PATH = Path(__file__).with_name("rbac_mcp.db")

SCHEMA_SQL = """
    PRAGMA foreign_keys = ON;
    
    CREATE TABLE IF NOT EXISTS users (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        username VARCHAR(64) NOT NULL UNIQUE,
        password_hash VARCHAR(255) NOT NULL,
        status VARCHAR(20) NOT NULL DEFAULT 'active',
        created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
    );
    
    CREATE TABLE IF NOT EXISTS roles (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        code VARCHAR(64) NOT NULL UNIQUE,
        name VARCHAR(100) NOT NULL,
        description VARCHAR(255),
        is_enabled INTEGER NOT NULL DEFAULT 1,
        created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
    );
    
    CREATE TABLE IF NOT EXISTS permissions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        perm_code VARCHAR(128) NOT NULL UNIQUE,
        resource VARCHAR(128) NOT NULL,
        action VARCHAR(64) NOT NULL,
        description VARCHAR(255),
        created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
    );
    
    CREATE TABLE IF NOT EXISTS user_roles (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        role_id INTEGER NOT NULL REFERENCES roles(id) ON DELETE CASCADE,
        assigned_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(user_id, role_id)
    );
    
    CREATE TABLE IF NOT EXISTS role_permissions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        role_id INTEGER NOT NULL REFERENCES roles(id) ON DELETE CASCADE,
        permission_id INTEGER NOT NULL REFERENCES permissions(id) ON DELETE CASCADE,
        granted_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(role_id, permission_id)
    );
"""

AUDIT_LOG_DDL = """
    CREATE TABLE IF NOT EXISTS audit_logs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        username VARCHAR(64) NOT NULL,
        perm_code VARCHAR(128) NOT NULL,
        tool_name VARCHAR(128) NOT NULL,
        result VARCHAR(20) NOT NULL,  -- SUCCESS / ERROR / DENIED / APPROVAL_REQUIRED / AUTH_FAILED / NO_CONTEXT
        duration_ms REAL NOT NULL DEFAULT 0,
        detail VARCHAR(255),
        created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
    );

    CREATE INDEX IF NOT EXISTS idx_audit_logs_user_id ON audit_logs(user_id);
    CREATE INDEX IF NOT EXISTS idx_audit_logs_created_at ON audit_logs(created_at);
"""


def get_connection() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn


def init_db_and_seed() -> None:
    """初始化 RBAC 五张表、审计日志表并写入教学演示数据（幂等）。"""
    with get_connection() as conn:
        conn.executescript(SCHEMA_SQL)
        conn.executescript(AUDIT_LOG_DDL)

        # 1. 预置用户：小王(研发, id=1)、老张(运维, id=2)
        conn.executemany(
            """
            INSERT OR IGNORE INTO users 
                (id, username, password_hash, status)
            VALUES 
                (?, ?, ?, ?)
            """,
            [
                (1, "xiaowang", "mock_hash_1", "active"),
                (2, "laozhang", "mock_hash_2", "active"),
            ],
        )

        # 2. 预置角色
        conn.executemany(
            """
            INSERT OR IGNORE INTO roles 
                (id, code, name, description, is_enabled)
            VALUES 
                (?, ?, ?, ?, ?)
            """,
            [
                (1, "employee", "普通研发/员工", "基础只读查询", 1),
                (2, "ops_admin", "运维管理员", "审计与生产变更权限", 1),
            ],
        )

        # 3. 预置 MCP 工具权限
        conn.executemany(
            """
            INSERT OR IGNORE INTO permissions 
                (id, perm_code, resource, action, description)
            VALUES 
                (?, ?, ?, ?, ?)
            """,
            [
                (
                    1,
                    "mcp:tool:get_pod_status:read",
                    "mcp_tool:get_pod_status",
                    "read",
                    "查询 Pod 状态",
                ),
                (
                    2,
                    "mcp:tool:read_auth_audit:read",
                    "mcp_tool:read_auth_audit",
                    "read",
                    "读取安全审计日志",
                ),
                (
                    3,
                    "mcp:tool:scale_deployment:execute",
                    "mcp_tool:scale_deployment",
                    "execute",
                    "调整生产副本数",
                ),
            ],
        )

        # 4. 用户-角色绑定：小王 -> employee，老张 -> ops_admin
        conn.executemany(
            """
            INSERT OR IGNORE INTO user_roles 
                (user_id, role_id)
            VALUES 
                (?, ?)
            """,
            [
                (1, 1),
                (2, 2),
            ],
        )

        # 5. 角色-权限绑定
        conn.executemany(
            """
            INSERT OR IGNORE INTO role_permissions 
                (role_id, permission_id)
            VALUES 
                (?, ?)
            """,
            [
                (1, 1),
                (2, 1),
                (2, 2),
                (2, 3),
            ],
        )
        conn.commit()


def check_user_permission(user_id: int, perm_code: str) -> tuple[bool, str]:
    """基于五张表校验用户状态、启用角色与目标权限。"""
    sql = """
        SELECT u.username, u.status
          FROM users u
         WHERE u.id = ?
    """

    perm_sql = """
        SELECT 'x'
          FROM user_roles ur
               JOIN roles r ON r.id = ur.role_id
               JOIN role_permissions rp ON rp.role_id = r.id
               JOIN permissions p ON p.id = rp.permission_id
         WHERE ur.user_id = ?
               AND r.is_enabled = 1
               AND p.perm_code = ?
         LIMIT 1
    """

    with get_connection() as conn:
        user_row = conn.execute(sql, (user_id,)).fetchone()

        if user_row is None:
            return False, f"用户 ID={user_id} 不存在"

        if user_row["status"] != "active":
            return False, f"用户 {user_row['username']} 状态异常（{user_row['status']}）"

        allowed = conn.execute(perm_sql, (user_id, perm_code)).fetchone() is not None
        return allowed, user_row["username"]


def write_audit_log(params: dict) -> None:
    """将一次 MCP 工具调用结果写入 audit_logs 表（首次写入时自动建表）。"""
    with get_connection() as conn:
        conn.execute(
            """
            INSERT INTO audit_logs 
                (user_id, username, perm_code, tool_name, result, duration_ms, detail) 
            VALUES 
                (?, ?, ?, ?, ?, ?, ?)
            """,
            tuple(params.values())
        )
        conn.commit()


if __name__ == '__main__':
    init_db_and_seed()
