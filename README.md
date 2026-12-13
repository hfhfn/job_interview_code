# 面试与学习代码合集

本仓库汇总了面试准备与学习过程中的三个独立项目，统一整理为一个仓库便于查阅。

## 目录结构

| 目录 | 说明 | 运行形态 | 端口 |
| --- | --- | --- | --- |
| [`agent-review/`](agent-review/) | 基于 **LangGraph + FastAPI + PostgreSQL(pgvector) + Langfuse** 的企业级 AI Agent MVP，具备跨会话长期记忆与工具调用能力。 | FastAPI Web（自带同源前端） | `8000` |
| [`mcp-auth-demo/`](mcp-auth-demo/) | 演示大模型 Agent 通过 **MCP（Model Context Protocol）** 调用工具时的身份认证、RBAC 权限校验与高危操作审批。 | MCP Server + CLI 演示 | `8100` |
| [`deepeval-course/`](deepeval-course/) | 使用 **DeepEval** 对 Agent / RAG 流程进行评测的课程示例代码。 | 按需执行的脚本 / pytest | — |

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
pwsh scripts/dev.ps1                 # 完整启动（含 docker compose）
pwsh scripts/dev.ps1 -SkipDocker     # 复用已启动的容器
pwsh scripts/dev.ps1 -DryRun         # 只打印命令
```

脚本会：启动依赖容器 → 同步三个 uv 环境 → 检查 Ollama `bge-m3` → 各开一个终端启动 `agent-review`(8000) 与 `mcp-auth-demo`(8100)。

> 若未使用一键脚本，也可以手动启动：
>
> ```bash
> # agent-review（需先 docker compose up -d，并确保 Ollama 已 pull bge-m3）
> cd agent-review && uv run uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
>
> # mcp-auth-demo（首次先 uv run python db.py 初始化 SQLite）
> cd mcp-auth-demo && uv run python mcp_server.py
> cd mcp-auth-demo && uv run python agent.py        # 另开终端跑演示
>
> # deepeval-course（需要 .env 中的有效 API Key）
> cd deepeval-course && uv run pytest
> ```

## 访问地址

| 服务 | 地址 |
| --- | --- |
| agent-review 前端 | http://localhost:8000/ |
| agent-review Swagger | http://localhost:8000/docs |
| Langfuse 控制台 | http://localhost:3000 |
| MCP Server | http://127.0.0.1:8100/mcp |

## 前置依赖

- **uv**（Python 包管理）
- **Docker Desktop**（仅 `agent-review` 需要）
- **Ollama** + `ollama pull bge-m3`（仅 `agent-review` 的向量嵌入需要）
- 各项目 `.env`（复制 `.env.example` 后填入自己的密钥）

## 安全说明

仓库中不包含任何真实密钥，示例配置请复制对应目录下的 `.env.example` 并填入自己的密钥。本地数据库（`*.db`）同样不入库。
