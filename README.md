# 面试与学习代码合集

本仓库汇总了面试准备与学习过程中的三个独立项目，统一整理为一个仓库便于查阅。

## 目录结构

| 目录 | 说明 | 运行形态 | 端口 |
| --- | --- | --- | --- |
| [`agent-review/`](agent-review/) | 基于 **LangGraph + FastAPI + PostgreSQL(pgvector) + Langfuse** 的企业级 AI Agent MVP，具备跨会话长期记忆与工具调用能力。 | FastAPI Web（自带同源前端） | `18082` |
| [`mcp-auth-demo/`](mcp-auth-demo/) | 演示大模型 Agent 通过 **MCP（Model Context Protocol）** 调用工具时的身份认证、RBAC 权限校验与高危操作审批。 | MCP Server + **Web 演示页** + CLI | `18100` |
| [`deepeval-course/`](deepeval-course/) | 使用 **DeepEval** 对 Agent / RAG 流程进行评测的课程示例代码。 | **评测结果看板** + pytest | `18200` |

> 端口全部避开 3000 / 5432 / 8000 / 8080 等常用端口，避免与本机其他服务冲突。

每个子目录内均有独立的 `README.md` / 教学文档，详见各自目录。

## 环境：每个子项目一个独立 uv 环境

三个项目依赖差异较大（`mcp-auth-demo` 是精确 pin，`agent-review` 浮动依赖，`deepeval` 依赖较重），因此**各用各的 `.venv`**，互不影响：

```bash
cd agent-review      && uv sync
cd mcp-auth-demo     && uv sync
cd deepeval-course   && uv sync
```

各目录下均有 `pyproject.toml` 与 `uv.lock`，`uv run` 会自动使用对应环境。

## 一键启动演示

```powershell
pwsh scripts/dev.ps1                   # 启动 PostgreSQL + agent-review + mcp-auth-demo
pwsh scripts/dev.ps1 -SkipDocker       # 复用已启动的容器
pwsh scripts/dev.ps1 -WithLangfuse     # 追加 Langfuse 全套（自动初始化 API Key）
pwsh scripts/dev.ps1 -WithDeepEval     # 追加评测看板（会先跑一遍评测，耗时较长）
pwsh scripts/dev.ps1 -DryRun           # 只打印命令
```

脚本会：启动依赖容器 → 同步三个 uv 环境 → 检查 `.env` → 各开一个终端启动服务。

> 手动启动：
>
> ```bash
> # agent-review
> cd agent-review && docker compose up -d
> cd agent-review && uv run python -m app.main
>
> # mcp-auth-demo（首次先 uv run python db.py 初始化 SQLite）
> cd mcp-auth-demo && uv run python mcp_server.py   # 打开 http://127.0.0.1:18100/
> cd mcp-auth-demo && uv run python agent.py        # 命令行版演示
>
> # deepeval-course
> cd deepeval-course && uv run python dashboard.py  # 跑评测 + 看板 http://127.0.0.1:18200/
> cd deepeval-course && uv run python dashboard.py --run-only   # 只跑评测
> cd deepeval-course && uv run pytest
> ```

## 访问地址

| 服务 | 地址 |
| --- | --- |
| agent-review 前端 | http://localhost:18082/ |
| agent-review Swagger | http://localhost:18082/docs |
| MCP 演示页面 | http://127.0.0.1:18100/ |
| MCP Server | http://127.0.0.1:18100/mcp |
| DeepEval 看板 | http://127.0.0.1:18200/ |
| agent-review 运行分析报告 | http://localhost:18082/report.html |
| Langfuse 控制台 | http://localhost:13000（admin@agent-review.local / agent-review-local） |
| PostgreSQL（docker） | `127.0.0.1:15432` |

## 前置依赖

- **uv**（Python 包管理）
- **Docker Desktop**（仅 `agent-review` 的 PostgreSQL 需要）
- **DeepSeek API Key**（对话模型）
- **SiliconFlow API Key**（嵌入模型 `BAAI/bge-m3`，`agent-review` 默认使用）
- 各项目 `.env`（复制 `.env.example` 后填入自己的密钥）

> `agent-review` 的嵌入默认走 SiliconFlow 远程接口；如需离线，可把 `EMBEDDING_PROVIDER` 改为 `ollama`，
> 并本地 `ollama pull bge-m3`（配置项 `OLLAMA_BASE_URL` / `OLLAMA_EMBEDDING_MODEL` 已保留）。

## 安全说明

仓库中不包含任何真实密钥，示例配置请复制对应目录下的 `.env.example` 并填入自己的密钥。本地数据库（`*.db`）同样不入库。
