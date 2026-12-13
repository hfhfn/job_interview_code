# 面试与学习代码合集

本仓库汇总了面试准备与学习过程中的三个独立项目，统一整理为一个仓库便于查阅。

## 目录结构

| 目录 | 说明 |
| --- | --- |
| [`agent-review/`](agent-review/) | 基于 **LangGraph + FastAPI + PostgreSQL(pgvector) + Langfuse** 的企业级 AI Agent MVP，具备跨会话长期记忆与工具调用能力。 |
| [`mcp-auth-demo/`](mcp-auth-demo/) | 演示大模型 Agent 通过 **MCP（Model Context Protocol）** 调用工具时的身份认证、RBAC 权限校验与高危操作审批。 |
| [`deepeval-course/`](deepeval-course/) | 使用 **DeepEval** 对 Agent / RAG 流程进行评测的课程示例代码。 |

每个子目录内均有独立的 `README.md` / 教学文档，详见各自目录。

## 使用说明

各子项目依赖相互独立，请进入对应目录后按其 README 安装依赖并运行。

```bash
cd agent-review      # 或 mcp-auth-demo / deepeval-course
```

## 安全说明

仓库中不包含任何真实密钥，示例配置请自行复制 `example.env`（如有）或参照 README 创建 `.env` 文件并填入自己的密钥。
