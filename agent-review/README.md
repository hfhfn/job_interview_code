# LangGraph Enterprise Agent MVP

一个基于 **LangGraph + FastAPI + PostgreSQL (`pgvector`) + Langfuse** 构建的企业级 AI Agent 最小可行性架构（MVP）。

本项目实现了一个**具备跨会话长期记忆与工具调用能力的个人技术顾问机器人**，采用 **DeepSeek** 作为推理大模型、**SiliconFlow (`BAAI/bge-m3`)** 作为语义向量嵌入模型，打通了从“对话状态持久化”、“语义化长期记忆沉淀与召回”到“全链路可观测性追踪”的完整工程闭环。

---

## 核心功能

* **双层记忆体系（短期状态 + 长期画像）**
  * **短期对话持久化**：基于 `AsyncPostgresSaver` 与 `thread_id` 自动保存多轮对话状态，支持服务重启后的断点续聊。
  * **跨会话长期记忆**：基于 `AsyncPostgresStore`（依托 PostgreSQL `pgvector` 向量检索）按 `user_id` 隔离存储用户偏好与架构约束；支持新会话自动语义召回与旁路自动提炼写入。
* **工具调用与多步推理（ReAct 闭环）**
  * 内置模拟微服务健康检查工具（`query_service_health`），Agent 可根据用户意图自主决定直接回答或触发工具查询后汇总结果。
* **全链路可观测性（Langfuse v4）**
  * 集成 `langfuse.langchain.CallbackHandler`，自动记录每次请求的节点执行拓扑（`recall -> agent -> tools -> memorize`）、LLM 输入输出、工具调用详情、耗时及 Token 消耗，并关联 `user_id` 与 `session_id`。
  * **生产化配置**：`environment` / `release` 标签区分环境与版本，`sample_rate` 控制采样率（生产建议 0.1~0.2，失败请求强制上报）。
  * **业务分数**：每次请求后自动上报 `recall_count` / `tool_call_count` / `has_tool_call` / `request_success`，可在 Langfuse Dashboards 里画趋势和告警。
  * **告警规则**：`scripts/setup_monitors.py` 一键创建 3 条 Monitor（P95 延迟、失败率、工具调用占比）。
  * **LLM 自动评分**：`scripts/judge.py` 用大模型按「相关性 / 依据性 / 有用性」给最近对话打分并写回 Langfuse。
  * **分析报告页**：`/report.html` 点击即生成，把 trace 数据翻译成初学者能看懂的结论与优化建议。
* **记忆可观测与运维管理接口**
  * 提供独立的 RESTful 接口，支持按用户查询/语义检索已沉淀的长期记忆，以及删除过期或错误的记忆条目。

---

## 系统架构与工作流

    [Client / FastAPI]
           │  (user_id, thread_id, message)
           ▼
    ┌─────────────────────────────────────────────────────────────┐
    │ LangGraph Workflow (Checkpointer: AsyncPostgresSaver)       │
    │                                                             │
    │  START ──► [recall] ──► [agent] ──(tool_calls?)──► [tools]  │
    │               │            │                          │     │
    │               │            │ (no tool calls)          │     │
    │               │            ▼                          │     │
    │               │        [memorize] ◄───────────────────┘     │
    │               │            │                                │
    │               ▼            ▼                                │
    │     (pgvector Search)  (pgvector Upsert)                    │
    │     AsyncPostgresStore ("memories", user_id)                │
    └─────────────────────────────────────────────────────────────┘
           │
           └──► [Langfuse CallbackHandler] ──► Langfuse UI (:13000)

---

## 目录结构

    agent-review/
    ├── docker-compose.yml        # PostgreSQL (pgvector) + Langfuse 容器编排
    ├── .env.example              # 环境变量配置模板
    ├── pyproject.toml            # Python 依赖声明 (Python >= 3.12)
    ├── README.md                 # 项目说明与使用文档
    ├── app/
    │   ├── __init__.py
    │   ├── config.py             # Pydantic Settings 配置管理
    │   ├── graph.py              # LangGraph 状态定义、工具与记忆编排
    │   └── main.py               # FastAPI 生命周期、连接池管理与 API 路由
    └── frontend/
        ├── index.html            # 单页前端（对话 + 长期记忆管理）
        └── vendor/               # 本地化的 marked / DOMPurify（Markdown 渲染）

---

## 快速开始

### 1. 环境准备

* Docker & Docker Compose
* Python `>= 3.12`
* 包管理工具推荐 `uv`（也可使用标准 `pip`）
* 可用的 **DeepSeek API Key**（对话模型）
* 可用的 **SiliconFlow API Key**（嵌入模型 `BAAI/bge-m3`）

### 2. 启动基础服务（PostgreSQL 必选，Langfuse 可选）

在项目根目录下执行：

    docker compose up -d

默认只启动：
* **PostgreSQL 16 (`pgvector`)**：监听 `localhost:15432`，应用库为 `agent_db`。

需要全链路追踪时，再追加 Langfuse v4 全套（ClickHouse / Redis / MinIO / Web / Worker，Web UI 监听 `http://localhost:13000`）：

    docker compose --profile langfuse up -d

Langfuse 相关服务全部置于 `langfuse` profile 下，未启用时不会拉取镜像。

所有持久化数据通过 bind mount 存放在项目内 `.data/` 目录（已加入 `.gitignore`），`docker compose down -v` 不会删除这些数据。

首次启动需要执行 PostgreSQL 与 ClickHouse 迁移，约 1–3 分钟。查看状态：

    docker compose ps

> **从旧版 v2 升级**：如果本机已有旧的 `langfuse/langfuse:2` 容器占用 3000 端口（本项目改用 13000），先移除它；旧版 `langfuse_db` 会在 `langfuse-db-init` 中被删除：
>
>    `docker rm -f agent_langfuse`
>    `docker compose up -d --remove-orphans`

### 3. 配置 API Key 与环境变量

1. 复制环境变量模板并填写配置：

    cp .env.example .env

2. Langfuse v4 首次启动时会根据 `.env` 中的 `LANGFUSE_PUBLIC_KEY` / `LANGFUSE_SECRET_KEY` 自动创建组织、项目与 API Key（`LANGFUSE_INIT_*`），无需在 UI 中手工创建。默认管理员账号：
   * 邮箱：`admin@agent-review.local`
   * 密码：`agent-review-local`

   （可在 `docker-compose.yml` 的 `LANGFUSE_INIT_*` 中修改，仅在首次初始化时生效。）

3. 编辑 `.env` 文件：

    ```text
    # LLM 配置（DeepSeek）
    LLM_API_KEY=sk-your-deepseek-api-key
    LLM_BASE_URL=https://api.deepseek.com
    CHAT_MODEL=deepseek-chat
    
    # SiliconFlow Embedding 配置（OpenAI 兼容接口，bge-m3 默认 1024 维）
    EMBEDDING_API_KEY=sk-your-siliconflow-api-key
    EMBEDDING_BASE_URL=https://api.siliconflow.cn/v1
    EMBEDDING_MODEL=BAAI/bge-m3
    EMBEDDING_DIMS=1024
    
    # PostgreSQL 连接串
    DATABASE_URL=postgresql://postgres:postgres_password@localhost:15432/agent_db
    
    # Langfuse 密钥
    LANGFUSE_PUBLIC_KEY=pk-lf-xxxxxxxx
    LANGFUSE_SECRET_KEY=sk-lf-xxxxxxxx
    LANGFUSE_HOST=http://localhost:13000
    ```

> **注意**：`bge-m3` 的输出向量维度为 `1024`。如果切换为其他 Embedding 模型，请同步修改 `EMBEDDING_DIMS` 为对应维度，并确保在首次建表前完成配置。

### 4. 安装依赖并启动 FastAPI 服务

使用 uv 同步依赖并启动（首次启动会自动在 PostgreSQL 中创建 checkpoints 与 store 向量表）：

    uv sync
    python -m app.main

服务启动后，可访问 `http://localhost:18082/docs` 查看自动生成的 Swagger API 文档。

### 5. 启动前端

前端为静态页面 `frontend`（入口 `index.html`，本地 Markdown 依赖位于 `vendor/`），无需 Node.js 或额外构建步骤，提供以下两种运行方式。

**方式 A：随后端同源访问（推荐）**

后端已通过 `StaticFiles` 托管前端，启动 FastAPI 后直接用浏览器打开：

    http://localhost:18082/

无需再启动任何前端进程，前端与 API 同源，不存在跨域问题。

**方式 B：分离静态服务器（便于前端独立调试）**

    python -m http.server 5173 --directory frontend

然后访问 `http://localhost:5173/`。页面会自动把 API 地址指向 `http://localhost:18082`，此时属于跨域请求，后端 CORS 已默认放行以下来源：

* `http://localhost:18082` / `http://127.0.0.1:18082`
* `http://localhost:5173` / `http://127.0.0.1:5173`

若前端换到其他端口或部署域名，请修改 `app/config.py` 中的 `cors_origins`（或通过环境变量 `CORS_ORIGINS`，逗号分隔）并重启后端。

**页面功能**

* 顶部状态灯通过 `GET /api/v1/health` 每 15 秒探活，显示后端连接状态。
* 左侧可设置 `用户 ID`（长期记忆隔离）与 `会话 ID`（短期上下文隔离），点击「新建会话」会生成新的 `thread_id`。
* 主区域与 Agent 对话，AI 回复按 Markdown 渲染（标题、列表、表格、代码块等），回复下方会展示本次召回的长期记忆条数与 Langfuse `trace_id`。
* 输入框上方提供一组演示用例，点击即可把完整问题填入输入框，回车发送，便于现场演示。
* 左侧「长期记忆」面板支持查看、语义检索和删除当前用户已沉淀的记忆。

> Markdown 渲染使用本地 `frontend/vendor/` 下的 marked 与 DOMPurify，无外网 CDN 依赖；所有渲染结果均经 DOMPurify 消毒。

> 前端默认使用 `u_1001` 作为初始用户 ID；两个方式下均无需登录，便于本地联调。

---

## 监控与告警（生产实践）

本地演示项目把「生产环境怎么用 Langfuse」的四个层次都实现了。核心思路：
**界面手动查 trace 只适合定位单次问题，大量对话时要让系统主动发现并推送问题。**

| 层级 | 做什么 | 本项目实现 |
| --- | --- | --- |
| L1 采集 | 每次请求自动上报 trace | `app/main.py` 的 `CallbackHandler` |
| L2 告警 | 指标超阈值自动通知 | `scripts/setup_monitors.py` |
| L3 自动评分 | LLM 当裁判给回答打分 | `scripts/judge.py` |
| L4 报告 | 把数据翻译成人话 | `/report.html` 分析报告页 |

### 环境与采样配置

在 `.env` 中：

```text
LANGFUSE_ENVIRONMENT=production   # 区分开发/生产，UI 里可按环境过滤
LANGFUSE_RELEASE=$(git rev-parse --short HEAD)   # 定位「哪个版本引入的问题」
LANGFUSE_SAMPLE_RATE=0.1          # 生产只采 10%，失败请求会强制上报
```

> 采样很重要：单条 trace 约 10~15 个 span，一天 10 万次请求就是 100 万+ 行。
> 全量上报会让 ClickHouse 存储和 Langfuse 成本线性膨胀。

### 业务分数

`chat` 接口在每次请求后自动上报 4 个分数，回答的是「业务是否正常」：

| 分数 | 类型 | 含义 | 异常说明 |
| --- | --- | --- | --- |
| `request_success` | 布尔 | 请求是否成功 | 均值 < 0.9 即失败率 > 10% |
| `recall_count` | 数值 | 本轮召回记忆条数 | 长期为 0 说明检索失效或全是新用户 |
| `tool_call_count` | 数值 | 本轮工具调用次数 | 异常高可能是死循环 |
| `has_tool_call` | 布尔 | 本轮是否调用了工具 | 占比异常高同上 |

### 告警规则

```bash
uv run python scripts/setup_monitors.py          # 创建 3 条规则
uv run python scripts/setup_monitors.py --list   # 查看
uv run python scripts/setup_monitors.py --delete # 删除
```

| 规则 | 条件 | 严重级别 |
| --- | --- | --- |
| P95 延迟过高 | 最近 1 小时 observation p95 延迟 > 8s | ALERT |
| 请求失败率过高 | 最近 1 小时 `request_success` 均值 < 0.9 | ALERT |
| 工具调用占比异常 | 最近 1 小时 `has_tool_call` 均值 > 0.8 | WARNING |

> **通知渠道**：规则本身只负责判定，实际推送需要先在 Langfuse UI 的
> `Settings → Integrations` 配置 Webhook（Slack / 飞书 / 钉钉均可）。
>
> **注意**：Langfuse 4.x 的 Monitors 只有 UI（tRPC）入口，没有公开 REST API，
> 因此脚本直接写 `monitors` 表。生产环境更推荐在 UI 里配置。

### 模型价格配置

Langfuse 需要模型价格表才能计算成本。DeepSeek 官方价是「人民币 / 百万 token」，
Langfuse 用「美元 / token」，脚本会自动换算：

```bash
uv run python scripts/setup_pricing.py              # 按 6.70 汇率配置
uv run python scripts/setup_pricing.py --rate 7.1   # 自定义汇率
uv run python scripts/setup_pricing.py --list       # 查看
uv run python scripts/setup_pricing.py --delete     # 删除
```

已配置的官方价格（CNY / 百万 tokens）：

| 模型 | 类型 | 空闲时段 | 高峰时段 |
| --- | --- | ---: | ---: |
| deepseek-flash | 输入（缓存命中） | 0.02 | 0.04 |
| deepseek-flash | 输入（未命中） | 1 | 2 |
| deepseek-flash | 输出 | 4 | 8 |
| deepseek-v4-pro | 输入（缓存命中） | 0.15 | 0.30 |
| deepseek-v4-pro | 输入（未命中） | 4.5 | 9 |
| deepseek-v4-pro | 输出 | 13.5 | 27 |

**自动识别高峰/空闲时段**

Langfuse 的 pricing tier 只支持按 usage 数量或 `model_parameters` / `metadata`
分档，没有时间维度。因此本项目在应用侧判断：

* `app/pricing_period.py` 按北京时间判断当前时段
  （周一至周五 9:00-12:00、14:00-18:00 为高峰，其余为空闲）；
* `chat` 接口把结果写入请求 metadata 的 `peak_period`（`peak` / `off_peak`）；
* Langfuse 的 Off-Peak 档位通过 `metadata.peak_period in ["off_peak"]` 自动匹配。

开关：`.env` 中 `DEEPSEEK_PEAK_PRICING=true`（默认开启）。

> 节假日无法仅凭日期判断，当前实现只区分工作日与周末。
> 如需精确处理法定节假日，可替换 `current_peak_period()` 的判定逻辑。

> **必须清缓存**：Langfuse 会把「模型匹配结果」（含「未找到」）缓存到 Redis。
> 新增价格后若不清缓存，成本会一直是 0。脚本已自动处理这一点。

单元测试：`uv run pytest`（覆盖 12 个时段边界场景）。

### LLM 自动评分

```bash
uv run python scripts/judge.py --limit 10        # 评最近 10 条
uv run python scripts/judge.py --hours 72        # 只看最近 72 小时
uv run python scripts/judge.py --dry-run         # 只打印不写回
```

评分维度（写入 Langfuse 后可在报告页看到）：

| 分数 | 含义 | 偏低时的建议 |
| --- | --- | --- |
| `judge_relevance` | 回答是否切题 | 检查 system prompt 与工具描述 |
| `judge_groundedness` | 是否基于上下文而非编造 | prompt 强调「只依据提供的信息作答」 |
| `judge_helpfulness` | 是否具体可执行 | 补充步骤或示例 |

### 分析报告页

访问 <http://localhost:18082/report.html>，选择时间窗口后点击「生成报告」。
**每次点击只查询一次**，不做后台轮询。

报告包含 7 个部分：

1. **总览** — 请求数、错误率、Token、缓存命中率、成本
2. **诊断结论** — 自动生成的可执行建议（按严重程度排序）
3. **耗时分布** — 各步骤 P50 / P95 / 最大值，带对比条形图
4. **Token 消耗** — 找到「Token 大户」
5. **业务指标** — 4 个业务分数的统计
6. **最近请求** — 可复制 trace_id 到 Langfuse 深挖
7. **术语说明** — 第一次看先读这节

也可以直接用 URL 参数打开即生成：

```text
http://localhost:18082/report.html?hours=24&auto=1
```

> 报告数据直接来自 ClickHouse（`events_core` / `scores` / `events_full`），
> 不依赖 Langfuse UI，因此可以嵌入任意内部看板。

---

## 接口说明与测试验证

> 前端主要使用以下接口。`GET /api/v1/health` 用于页面探活，返回 `{"status": "ok", "version": "1.0.0"}`。

### 1. 发送对话消息 `POST /api/v1/chat`

#### 第一步：在会话 1 中告知技术偏好（触发长期记忆沉淀）

    curl -X POST "http://localhost:18082/api/v1/chat" \
      -H "Content-Type: application/json" \
      -d '{
        "user_id": "u_1001",
        "thread_id": "session_01",
        "message": "记住，我所有的后端项目都强制使用 Python 3.12、FastAPI 和 PostgreSQL，不要给我推荐 Java 方案。"
      }'

#### 第二步：开启全新会话 2 验证跨会话记忆召回与工具调用

    curl -X POST "http://localhost:18082/api/v1/chat" \
      -H "Content-Type: application/json" \
      -d '{
        "user_id": "u_1001",
        "thread_id": "session_02",
        "message": "帮我设计一个高并发订单系统的技术选型，顺便查一下 billing-worker 的健康状态。"
      }'

预期返回效果：
* 响应体中的 `recalled_memories` 会召回刚才记录的 Python + FastAPI + PostgreSQL 偏好。
* 回复内容会遵循该技术栈约束进行架构选型，同时调用 `query_service_health` 工具反馈 `billing-worker` 的当前状态（`Degraded`）。
* 打开 `http://localhost:13000` 可在 **Tracing** 页面中查看本次请求的完整执行链路。

### 2. 查询用户长期记忆 `GET /api/v1/memories/{user_id}`

支持查看全部记忆，或通过 `query` 参数进行向量语义检索：

    # 查看用户 u_1001 的所有长期记忆
    curl "http://localhost:18082/api/v1/memories/u_1001"
    
    # 按语义检索相关记忆
    curl "http://localhost:18082/api/v1/memories/u_1001?query=后端技术栈"

### 3. 删除指定长期记忆 `DELETE /api/v1/memories/{user_id}/{memory_key}`

当记录了错误或过时的偏好时，可通过接口返回的 `key` 进行删除：

    curl -X DELETE "http://localhost:18082/api/v1/memories/u_1001/<memory_key>"

---

## 常见问题排查

* **Langfuse 导入报错 (`Cannot find reference 'callback' in 'langfuse'`)**
  * 请使用 `from langfuse.langchain import CallbackHandler` 导入。`langfuse >= 5.0` 的 `CallbackHandler()` 不再接受 `secret_key` / `user_id` 等构造参数，密钥通过 `LANGFUSE_PUBLIC_KEY` / `LANGFUSE_SECRET_KEY` / `LANGFUSE_HOST` 环境变量注入（代码已自动同步本地配置），用户与会话信息通过 `config["metadata"]` 中的 `langfuse_user_id` 与 `langfuse_session_id` 传递。
* **Tracing 页面为空 / 上报无效**
  * `langfuse` Python SDK 5.x 只通过 OpenTelemetry（`/api/public/otel/v1/traces`）上报，**服务端必须是 v3+**。旧版 v2 服务端没有该接口（返回 404），追踪会被静默丢弃，且 SDK 无法解析 v2 的 API 响应。本项目已升级为 Langfuse v4，请确认 `docker compose ps` 中 `langfuse-web` / `langfuse-worker` / `clickhouse` / `redis` / `minio` 均正常运行。
  * 确认 `.env` 中的 `LANGFUSE_PUBLIC_KEY` / `LANGFUSE_SECRET_KEY` 是当前 v4 项目实际的 Key；若首次启动后修改过 `.env`，重建 Langfuse 数据卷或通过 UI 重新生成 Key。
* **Chat 接口返回 500 / Embedding 404**
  * 语义嵌入走 SiliconFlow 的 OpenAI 兼容接口（`EMBEDDING_BASE_URL` + `EMBEDDING_API_KEY`，模型 `BAAI/bge-m3`），与 DeepSeek 对话接口相互独立，请勿混用 Key。
* **前端接口请求被浏览器拦截（CORS）**
  * 同源方式（`http://localhost:18082/`）托管前端不会触发跨域；分离部署时请确认前端地址已加入 `app/config.py` 的 `cors_origins`（或环境变量 `CORS_ORIGINS`）。
* **Docker Compose 初始化容器 `langfuse-db-init` 退出报错 (`exit 1`)**
  * 请检查 `langfuse-db-init` 服务是否配置了 `pg_isready` 循环等待及 `CREATE DATABASE langfuse_db;` 判断脚本；如修改过数据库密码，需执行 `docker compose down -v` 清理旧数据卷后重启。
* **更改 Embedding 模型维度后向量写入/检索报错**
  * `AsyncPostgresStore` 在首次执行 `await store.setup()` 时会按 `EMBEDDING_DIMS` 固定创建向量列。若从 `1536` 维切换至 `bge-m3` 的 `1024` 维，需在测试环境中清理旧的 `store` 相关数据表后重启服务重建索引。

---

## 会话历史接口

短期对话通过 LangGraph `AsyncPostgresSaver` 持久化在 PostgreSQL 的 `checkpoints` 表中，前端可据此恢复历史：

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/v1/threads?user_id=&limit=30` | 列出历史会话（含消息数、最后一条消息、更新时间） |
| GET | `/api/v1/threads/{thread_id}/messages` | 读取指定会话的完整消息历史 |
| DELETE | `/api/v1/threads/{thread_id}` | 删除指定会话（不影响长期记忆） |

前端左侧「历史会话」列表点击即可切换并恢复上下文；「新建会话」只切换 thread_id，旧会话仍保留在列表中。
