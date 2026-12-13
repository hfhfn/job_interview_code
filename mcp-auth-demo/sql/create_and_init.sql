-- 1. 用户表
CREATE TABLE users (
    id BIGSERIAL PRIMARY KEY,
    username VARCHAR(64) NOT NULL UNIQUE,
    password_hash VARCHAR(255) NOT NULL,
    status VARCHAR(20) NOT NULL DEFAULT 'active', -- active / disabled / locked
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 2. 角色表
CREATE TABLE roles (
    id BIGSERIAL PRIMARY KEY,
    code VARCHAR(64) NOT NULL UNIQUE, -- 如 employee, ops_admin, security_auditor
    name VARCHAR(100) NOT NULL,
    description VARCHAR(255),
    is_enabled BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 3. 权限表（将资源与动作显式建模，适配 API / MCP Tool 治理）
CREATE TABLE permissions (
    id BIGSERIAL PRIMARY KEY,
    perm_code VARCHAR(128) NOT NULL UNIQUE,  -- 如 mcp:tool:get_pod_status:execute
    resource VARCHAR(128) NOT NULL,          -- 如 mcp_tool:scale_deployment 或 /api/v1/pods
    action VARCHAR(64) NOT NULL,             -- 如 read, execute, approve
    description VARCHAR(255),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 4. 用户-角色关联表
CREATE TABLE user_roles (
    id BIGSERIAL PRIMARY KEY,
    user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    role_id BIGINT NOT NULL REFERENCES roles(id) ON DELETE CASCADE,
    assigned_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_user_role UNIQUE (user_id, role_id)
);

CREATE INDEX idx_user_roles_user_id ON user_roles(user_id);
CREATE INDEX idx_user_roles_role_id ON user_roles(role_id);

-- 5. 角色-权限关联表
CREATE TABLE role_permissions (
    id BIGSERIAL PRIMARY KEY,
    role_id BIGINT NOT NULL REFERENCES roles(id) ON DELETE CASCADE,
    permission_id BIGINT NOT NULL REFERENCES permissions(id) ON DELETE CASCADE,
    granted_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_role_permission UNIQUE (role_id, permission_id)
);

CREATE INDEX idx_role_permissions_role_id ON role_permissions(role_id);
CREATE INDEX idx_role_permissions_permission_id ON role_permissions(permission_id);

-- 6. MCP 工具调用审计日志表（不设外键，审计记录需独立留存）
CREATE TABLE audit_logs (
    id BIGSERIAL PRIMARY KEY,
    user_id BIGINT NOT NULL,           -- 调用者用户 ID
    username VARCHAR(64) NOT NULL,     -- 冗余用户名，便于追溯
    perm_code VARCHAR(128) NOT NULL,   -- 本次调用依赖的权限码
    tool_name VARCHAR(128) NOT NULL,   -- MCP 工具名
    result VARCHAR(20) NOT NULL,       -- SUCCESS / ERROR / DENIED / APPROVAL_REQUIRED / AUTH_FAILED / NO_CONTEXT
    duration_ms NUMERIC(10, 2) NOT NULL DEFAULT 0,
    detail VARCHAR(255),               -- 错误信息等补充说明
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_audit_logs_user_id ON audit_logs(user_id);
CREATE INDEX idx_audit_logs_created_at ON audit_logs(created_at);


--SELECT EXISTS (
--    SELECT 1
--    FROM user_roles ur
--    JOIN roles r ON r.id = ur.role_id
--    JOIN role_permissions rp ON rp.role_id = r.id
--    JOIN permissions p ON p.id = rp.permission_id
--    WHERE ur.user_id = :user_id
--      AND r.is_enabled = TRUE
--      AND p.perm_code = :perm_code
--) AS has_permission;