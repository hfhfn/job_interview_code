# MCP 工具调用权限验证

> 一个用于演示 **「大模型 Agent 通过 MCP（Model Context Protocol）调用工具时，如何在服务端完成身份认证与细粒度权限控制」** 的最小可运行项目。

当 Agent 能调用「查询 Pod 状态」「读取安全审计日志」「调整生产副本数」这类真实运维工具时，仅靠提示词约束是远远不够的。本项目在 **MCP 工具执行入口** 加入三层防线：

1. **身份认证**：校验调用方携带的 JWT，确认「你是谁」；
2. **RBAC 权限校验**：基于关系数据库五张表，确认「你能否调用这个工具」；
3. **高危操作审批**：对生产变更类工具，额外要求有效审批单号。

配套一个命令行 Agent 客户端，用 5 个典型场景直观展示「允许 / 拒绝 / 待审批」的完整链路。

---

## 目录

- [项目简介](#项目简介)
- [核心特性](#核心特性)
- [技术方案](#技术方案)
- [数据库设计](#数据库设计)
- [项目结构](#项目结构)
- [快速开始](#快速开始)
- [关键实现说明](#关键实现说明)
- [可改进方向](#可改进方向)
- [免责声明](#免责声明)

---

## 项目简介

MCP 让 Agent 能以统一协议发现并调用外部系统的工具，但当工具指向生产环境时，权限边界必须落在 **服务端** 而不是 Agent 端：

- Agent 可能被提示词注入诱导调用越权工具；
- 同一个 Agent 可能代表不同身份的用户执行操作；
- 用户的角色、状态可能在 Token 有效期内被调整，权限需要实时生效。

本项目围绕以上问题实现了一个教学级 Demo：Agent 在调用工具时携带用户 JWT，MCP Server 在工具真正执行前解析身份、查询 RBAC 关联表、按需校验审批单，未通过则直接返回拒绝信息，业务代码完全不会被执行。

> 本项目的工具实现（Pod 状态、审计日志、扩容）均为 Mock 数据，仅用于演示权限链路，不连接真实集群。

---

## 核心特性

- **工具级鉴权装饰器**：`@require_permission(perm_code=...)` 一行接入，业务代码零侵入。
- **JWT 只承载身份**：Token 内仅包含 `user_id` / `username`，权限不写入 Token，角色调整、权限回收可即时生效。
- **标准 RBAC 五表模型**：用户、角色、权限及两张关联表，支持用户与角色、角色与权限的多对多关系。
- **高危操作二次校验**：`require_approval=True` 的工具需额外提供 `X-Approval-Ticket` 审批单号。
- **双数据库方案**：开箱即用的 SQLite（零配置演示）+ 面向生产的 PostgreSQL 建表脚本（含索引）。
- **可运行的效果演示**：内置 Agent 客户端，覆盖允许、越权拒绝、待审批、审批放行等 5 个场景。
- **审计日志落库**：每次工具调用（成功、执行异常、权限拦截、待审批、认证失败）都会将用户、权限码、工具名、结果与耗时写入 SQLite 的 `audit_logs` 表，同时打印到控制台。

---

## 技术方案

### 组件构成

| 文件 | 职责 |
| --- | --- |
| `mcp_server.py` | MCP Server 入口，定义 3 个工具并通过 `streamable-http` 暴露在 `127.0.0.1:18100/mcp` |
| `auth.py` | JWT 签发/解析 + `require_permission` 鉴权装饰器 + 审批单校验 |
| `db.py` | SQLite 建表、幂等种子数据、RBAC 权限查询、审计日志写入 |
| `agent.py` | 演示用 Agent 客户端：签发用户 Token、规划工具调用、打印结果 |
| `sql/create_and_init.sql` | 面向 PostgreSQL 的生产级建表 DDL（含索引与约束） |
| `rbac_mcp.db` | SQLite 演示数据库（首次初始化后生成） |

### 技术栈

- Python 3.12+（类型注解、`asyncio`）
- MCP Python SDK（`mcp[cli]`，HTTP 传输：`streamable-http`）
- `pyjwt`：JWT 签发与校验（HS256）
- `pydantic`：Token Claims 建模
- SQLite / PostgreSQL：RBAC 数据存储
- `httpx`：Agent 侧 HTTP 客户端

### 鉴权链路

```mermaid
sequenceDiagram
    participant A as Agent 客户端
    participant S as MCP Server
    participant D as RBAC 数据库

    A->>S: call_tool(tool, args) + Authorization: Bearer <JWT>
    S->>S: require_permission 解析并校验 JWT
    alt Token 缺失或无效
        S->>D: 写入审计日志 result=AUTH_FAILED
        S-->>A: [认证失败] ...
    else Token 有效
        S->>D: 校验用户状态 + 五表 JOIN 查询 perm_code
        alt 用户不存在 / 状态异常 / 无对应权限
            S->>D: 写入审计日志 result=DENIED
            S-->>A: [权限拦截] ...
        else 权限校验通过
            opt 工具标记 require_approval
                S->>S: 校验 X-Approval-Ticket
                alt 审批单缺失或无效
                    S->>D: 写入审计日志 result=APPROVAL_REQUIRED
                    S-->>A: [需要人工审批] ...
                end
            end
            S->>S: 执行业务逻辑
            S->>D: 写入审计日志 result=SUCCESS / ERROR
            S-->>A: 工具执行结果
        end
    end
```

整个校验发生在工具函数的包装层中，**任何一步失败都会在业务逻辑执行前返回**，从而保证越权请求不会产生副作用；同时每个分支的最终结果都会写入审计表，拒绝行为同样留痕。

### 关键设计取舍

| 设计点 | 做法 | 原因 |
| --- | --- | --- |
| 权限是否写入 JWT | 不写入，每次实时查库 | 角色调整、权限回收可立即生效，避免 Token 过期前权限残留 |
| 鉴权位置 | MCP Server 端装饰器 | Agent 端不可信，权限判断必须由服务端完成 |
| 权限码格式 | `mcp:tool:<tool_name>:<action>` | 自描述、可扩展到 REST 资源与动作，便于集中治理 |
| 拒绝方式 | 返回 `[权限拦截]` 文本结果 | Demo 中便于 Agent 直接展示原因；生产环境建议改为结构化错误码 |
| 数据库选型 | SQLite 演示 + PG DDL | SQLite 零配置便于复现，生产 DDL 便于直接迁移 |

### 工具与权限映射

| MCP 工具 | 参数 | 所需权限码 | 是否需审批 |
| --- | --- | --- | --- |
| `get_pod_status` | `namespace` | `mcp:tool:get_pod_status:read` | 否 |
| `read_auth_audit` | `day` | `mcp:tool:read_auth_audit:read` | 否 |
| `scale_deployment` | `deployment`, `replicas` | `mcp:tool:scale_deployment:execute` | 是（`X-Approval-Ticket`） |

---

## 数据库设计

### ER 关系

```mermaid
erDiagram
    users ||--o{ user_roles : "被分配"
    roles ||--o{ user_roles : "分配给"
    roles ||--o{ role_permissions : "拥有"
    permissions ||--o{ role_permissions : "授予"

    users {
        int id PK
        varchar username UK
        varchar password_hash
        varchar status
        timestamp created_at
    }
    roles {
        int id PK
        varchar code UK
        varchar name
        varchar description
        int is_enabled
        timestamp created_at
    }
    permissions {
        int id PK
        varchar perm_code UK
        varchar resource
        varchar action
        varchar description
        timestamp created_at
    }
    user_roles {
        int id PK
        int user_id FK
        int role_id FK
        timestamp assigned_at
    }
    role_permissions {
        int id PK
        int role_id FK
        int permission_id FK
        timestamp granted_at
    }
    audit_logs {
        int id PK
        int user_id
        varchar username
        varchar perm_code
        varchar tool_name
        varchar result
        real duration_ms
        varchar detail
        timestamp created_at
    }
```

> `audit_logs` 不设外键，避免用户删除后审计记录被级联清除。

### 数据表说明

| 表 | 作用 | 关键字段 |
| --- | --- | --- |
| `users` | 用户主体 | `username` 唯一；`status` 支持 `active / disabled / locked` |
| `roles` | 角色定义 | `code` 唯一；`is_enabled` 控制角色是否生效 |
| `permissions` | 权限点 | `perm_code` 唯一；`resource` + `action` 显式建模资源与动作 |
| `user_roles` | 用户-角色关联 | `UNIQUE(user_id, role_id)`，级联删除 |
| `role_permissions` | 角色-权限关联 | `UNIQUE(role_id, permission_id)`，级联删除 |
| `audit_logs` | MCP 工具调用审计 | 记录 `user_id`、`username`、`perm_code`、`tool_name`、`result`、`duration_ms`、`detail`、`created_at`；按用户与时间建索引 |

> `db.py` 中使用 SQLite 方言建表并写入种子数据；`sql/create_and_init.sql` 是等价的 PostgreSQL 生产版 DDL，使用 `BIGSERIAL`、`TIMESTAMPTZ`、`BOOLEAN`，并为外键列及审计表的查询列建立了索引。

### 权限校验 SQL

`db.py` 中的核心校验分为两步：

1. 查询用户是否存在、状态是否为 `active`；
2. 通过 `user_roles → roles → role_permissions → permissions` 四表 JOIN，判断该用户是否存在「启用角色 → 目标权限」的关联：

```sql
SELECT 1
  FROM user_roles ur
       JOIN roles r ON r.id = ur.role_id
       JOIN role_permissions rp ON rp.role_id = r.id
       JOIN permissions p ON p.id = rp.permission_id
 WHERE ur.user_id = ?
       AND r.is_enabled = 1
       AND p.perm_code = ?
 LIMIT 1
```

只有用户正常、角色启用、且权限码匹配时才放行。

### 演示数据与权限矩阵

| 用户 | 角色 | `get_pod_status` | `read_auth_audit` | `scale_deployment` |
| --- | --- | :---: | :---: | :---: |
| `xiaowang`（小王，id=1） | `employee` 普通员工 | ✅ | ❌ | ❌ |
| `laozhang`（老张，id=2） | `ops_admin` 运维管理员 | ✅ | ✅ | ✅（需审批） |

种子数据通过 `INSERT OR IGNORE` 写入，`init_db_and_seed()` 可重复执行而不会产生重复数据。

### 审计日志

每次 MCP 工具调用结束后，`auth.py` 的鉴权装饰器都会调用 `db.write_audit_log()` 写入一条审计记录，**无论成功还是失败**。`result` 字段取值如下：

| result | 含义 |
| --- | --- |
| `SUCCESS` | 鉴权通过且工具执行成功 |
| `ERROR` | 鉴权通过但工具执行抛出异常 |
| `DENIED` | 用户状态异常或缺少所需权限 |
| `APPROVAL_REQUIRED` | 权限校验通过，但缺少有效审批单号 |
| `AUTH_FAILED` | Token 缺失、过期或签名无效 |
| `NO_CONTEXT` | 调用缺少 MCP 请求上下文 |

> 认证失败时无法确定用户身份，审计记录使用 `user_id=0`、`username='unknown'` 作为占位。

表不存在时会自动创建，因此无需手动重建数据库。工具调用后可直接查询：

```bash
# 查看最近 10 条审计
sqlite3 rbac_mcp.db \
  "SELECT id, user_id, username, tool_name, result, detail, duration_ms, created_at
     FROM audit_logs ORDER BY id DESC LIMIT 10;"

# 只看失败记录
sqlite3 rbac_mcp.db \
  "SELECT username, tool_name, result, detail FROM audit_logs
    WHERE result != 'SUCCESS' ORDER BY id DESC;"
```

> `created_at` 使用 SQLite 的 `CURRENT_TIMESTAMP`，即 **UTC 时间**（比北京时间早 8 小时）。生产环境建议统一存储 UTC 并在展示层转换。

---

## 项目结构

```text
mcp_auth_demo/
├── agent.py                  # 演示 Agent：模拟用户发起工具调用
├── auth.py                   # JWT 签发/解析 + 权限装饰器 + 审批校验
├── db.py                     # SQLite 建表、种子数据、权限查询、审计写入
├── mcp_server.py             # MCP Server 与 3 个工具定义
├── rbac_mcp.db               # SQLite 数据库（运行 db.py 后生成/填充）
├── sql/
│   └── create_and_init.sql   # PostgreSQL 生产版建表 DDL
├── .gitignore
└── README.md
```

---

## 快速开始

### 1. 环境要求

- Python **3.12+**
- 可访问 PyPI（或使用国内镜像源）

### 2. 安装依赖

```bash
# 建议使用虚拟环境
python3 -m venv .venv
source .venv/bin/activate

pip install "mcp[cli]>=2.3.0" "pyjwt>=2.15.1" "pydantic>=2.14.4" "httpx>=0.29.0"
```

如果使用 `uv`，依赖清单（`pyproject.toml`）与 `uv.lock` 在当前工作区已被移除，可从历史提交恢复后再同步：

```bash
git show cf7944c:pyproject.toml > pyproject.toml
git show cf7944c:uv.lock > uv.lock
uv sync
```

### 3. 初始化数据库（可选）

`rbac_mcp.db` 不入库，首次使用请先初始化（幂等，可重复执行）：

```bash
python db.py
```

该脚本会创建 RBAC 五张表、`audit_logs` 审计表，并写入演示用户、角色与权限，**幂等**，可重复执行。

### 4. 启动 MCP Server

```bash
uv run python mcp_server.py
```

服务将以 `streamable-http` 传输方式监听 `http://127.0.0.1:18100/mcp`。

同时提供 **Web 演示页面**，直接浏览器打开 <http://127.0.0.1:18100/> 即可：

* 选择调用身份（小王 / 老张）与演示场景；
* 实时展示「身份认证 → RBAC 校验 → 审批校验 → 工具执行」完整链路；
* 底部列出最近 30 条审计日志。

> 页面由 `web_ui.py` 通过 MCP Server 的 `custom_route` 注册，与 MCP 共用 18100 端口，不额外占用端口。

### 5. 运行演示 Agent（命令行版）

另开一个终端，保持 Server 运行：

```bash
uv run python agent.py
```

Agent 会依次模拟以下 5 个场景：

| # | 用户 | 请求 | 预期结果 |
| --- | --- | --- | --- |
| 1 | 小王 | 查看核心服务 Pod 状态 | ✅ 执行成功 |
| 2 | 小王 | 查询登录安全审计 | ⛔ 权限拦截（缺少 `read_auth_audit` 权限） |
| 3 | 老张 | 查询登录安全审计 | ✅ 执行成功 |
| 4 | 老张 | 扩容 `order-service` 到 6 副本 | ⏳ 需要人工审批（无审批单） |
| 5 | 老张 | 同上，携带 `APPROVED-2026` 审批单 | ✅ 执行成功 |

> 认证信息通过 HTTP Header 传递：身份使用 `Authorization: Bearer <JWT>`，审批使用 `X-Approval-Ticket: APPROVED-2026`。

### 常见问题

| 现象 | 处理方式 |
| --- | --- |
| `ModuleNotFoundError: No module named 'mcp'` | 确认已激活虚拟环境并安装 `mcp[cli]` |
| `No module named 'httpx2'` | `agent.py` 中 import 的是 `httpx2`，而依赖声明为 `httpx`，请统一为 `import httpx` 或安装对应包 |
| 端口 18100 被占用 | 修改 `mcp_server.py` 末尾的 `port`，并同步修改 `agent.py` 的 `MCP_URL`（默认 18100，避开常用端口） |
| 权限修改后仍被拒绝 | 确认修改的是 `rbac_mcp.db` 中的关联表，且角色 `is_enabled=1`、用户 `status='active'` |

---

## 关键实现说明

### 鉴权装饰器执行流程（`auth.py`）

```python
@mcp.tool()
@require_permission(perm_code="mcp:tool:scale_deployment:execute",
                    require_approval=True)
async def scale_deployment(deployment: str, replicas: int, ctx: Context) -> str:
    ...
```

`require_permission` 返回的 wrapper 会依次完成：

1. 从 `ctx.request_context.request` 读取 HTTP Header，解析 `Authorization: Bearer <JWT>`；
2. 用 `pyjwt` 校验签名与算法，转换为 `TokenClaims(user_id, username)`；
3. 通过 `asyncio.to_thread` 调用同步的 `check_user_permission`，避免阻塞事件循环；
4. 若 `require_approval=True`，再校验 `X-Approval-Ticket`；
5. 每个分支的最终结果（`SUCCESS`、`ERROR`、`DENIED`、`APPROVAL_REQUIRED`、`AUTH_FAILED`、`NO_CONTEXT`）都会写入审计表并打印到控制台；只有全部校验通过才会执行原工具函数。

由于权限在每次调用时实时查库，管理员在数据库中调整角色或禁用用户后，**无需等待 Token 过期即可生效**。

### 装饰器顺序

`@mcp.tool()` 必须位于 `@require_permission(...)` 之上：MCP SDK 拿到的是已经被鉴权包装后的函数，`functools.wraps` 会保留原函数的签名与注解，因此工具参数 Schema 仍能被正确生成，同时所有调用都会经过鉴权层。

---

## 可改进方向

当前项目定位为教学 Demo，以下是从「可上线」角度值得继续完善的点。

### 安全与认证

- **JWT 密钥硬编码**：`JWT_SECRET` 直接写在 `auth.py` 中，应改为环境变量 / 密钥管理服务，并支持轮换。
- **Token 缺少时效与撤销机制**：建议加入 `exp`、`iat`、`jti`，配合短期 Access Token + Refresh Token；必要时维护撤销名单。
- **密码为 Mock**：`password_hash` 是占位字符串，应接入 argon2/bcrypt，并实现真实的登录签发接口，而不是由 Agent 本地调用 `issue_user_token`。
- **审批单可伪造**：`X-Approval-Ticket` 目前只是与固定字符串比较，且由客户端直接传入，任何人构造请求头即可绕过。生产环境应由审批服务签发**带签名、有时效、一次性、绑定工具与参数**的审批凭证，并在服务端验签。
- **传输安全**：生产环境应启用 TLS，并按 MCP 规范接入 OAuth 2.1 资源服务器能力，在连接层而非仅工具调用层做认证。
- **防刷与防重放**：增加限流、调用频率控制、`jti` 去重等机制。
- **敏感文件**：`rbac_mcp.db` 未纳入 `.gitignore`，且 `.env` 中可能存放密钥，建议忽略本地数据库与密钥文件。

### 权限模型

- **仅工具级授权**：目前只校验「能否调用某工具」，未约束参数。例如应限制可操作的命名空间、 Deployment 白名单和副本数上限。
- **可演进为 ABAC / 策略引擎**：引入属性（环境、租户、时间、资源标签）或 OPA 等策略引擎，实现更细粒度控制。
- **通配符与继承**：可支持 `mcp:tool:*:read` 之类的通配权限，以及角色继承。
- **权限缓存**：每次调用都查库会增加延迟，可加入带 TTL 的本地/Redis 缓存，并在权限变更时主动失效。

### 审批流程

- 将审批单落到数据库（审批人、审批时间、有效期、使用状态、关联参数），支持单次使用与过期作废。
- 高风险操作支持多人会签、审批理由与操作回滚预案。

### 数据层与性能

- **SQLite 并发限制**：写操作单写者模型不适合多实例部署，生产应切换 PostgreSQL / MySQL；`sql/create_and_init.sql` 已提供 PG 版本。
- **连接管理**：当前每次权限校验都新建连接，建议使用连接池或异步驱动（如 `asyncpg`），并开启 WAL 模式。
- **迁移与初始化分离**：将建表与种子数据从业务代码中拆出，引入 Alembic 等迁移工具；生产环境禁止自动写入演示数据。
- **Schema 一致性**：PG DDL 中有 `updated_at`，SQLite Schema 中没有，建议对齐。

### 工程化与可观测性

- **审计字段可继续增强**：建议增加 `request_id`、客户端 IP、工具参数摘要、审批单号等字段，并将审计日志接入集中式日志系统；认证失败记录目前使用 `user_id=0` 占位，可改为可空字段或单独的事件类型。
- **错误返回方式**：越权目前以普通文本结果返回，Agent 可能误判为成功。建议使用 MCP 错误协议或统一错误码（如 `PERMISSION_DENIED`、`APPROVAL_REQUIRED`）。
- **配置外置**：主机、端口、数据库路径、密钥等改为环境变量或 `pydantic-settings`。
- **依赖管理**：恢复 `pyproject.toml` / `uv.lock` 并锁定版本；统一 `httpx` 与 `httpx2` 的引用。
- **代码质量**：引入 `ruff`、`mypy` 与 CI，保持类型注解与格式一致。

### 测试

- 为权限矩阵编写**单元测试**（用户状态、角色启用、权限匹配、审批分支）。
- 使用 MCP 测试客户端编写**集成测试**，覆盖「允许 / 拒绝 / 待审批 / 审批放行」四条路径。
- 增加**安全回归测试**：伪造 Token、过期 Token、越权调用、伪造审批单等。

### 功能扩展

- 对 MCP 的 Resources 与 Prompts 同样实施权限控制。
- 增加管理后台，用于用户/角色/权限的可视化维护。
- 工具实现对接真实 Kubernetes / 日志平台，并补充超时、重试、熔断与操作回滚。

---

## 免责声明

本项目仅用于技术学习与教学演示，工具输出均为 Mock 数据。请勿将当前实现直接用于生产环境，生产部署前务必完成上文「安全与认证」「审批流程」中的加固项。

作者：骆昊 · 版本：0.0.1
