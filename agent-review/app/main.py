import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from langchain_core.messages import HumanMessage
from langchain_ollama import OllamaEmbeddings
from langfuse import get_client
from langfuse.langchain import CallbackHandler
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.store.postgres.aio import AsyncPostgresStore
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool
from pydantic import BaseModel, Field

from app.config import get_settings
from app.graph import build_agent_graph

settings = get_settings()

# Langfuse v5 的全局 Client 从环境变量读取密钥与地址，这里将本地配置同步过去
os.environ.setdefault("LANGFUSE_PUBLIC_KEY", settings.langfuse_public_key)
os.environ.setdefault("LANGFUSE_SECRET_KEY", settings.langfuse_secret_key)
os.environ.setdefault("LANGFUSE_HOST", settings.langfuse_host)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # 语义向量由本地 Ollama 的 bge-m3 提供，与 LLM 的 OpenAI 兼容接口解耦
    embeddings = OllamaEmbeddings(
        base_url=settings.ollama_base_url,
        model=settings.embedding_model,
    )

    # autocommit=True 与 dict_row 是 LangGraph Postgres 持久化组件的必需配置
    async with AsyncConnectionPool(
            conninfo=settings.database_url,
            max_size=20,
            kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row},
    ) as pool:
        # 短期记忆
        checkpointer = AsyncPostgresSaver(pool)
        # 长期记忆
        store = AsyncPostgresStore(
            pool,
            index={
                "dims": settings.embedding_dims,
                "embed": embeddings,
                "fields": ["content"],
            },
        )

        # 首次启动自动创建 checkpoints 与 store 相关数据表及 pgvector 索引
        await checkpointer.setup()
        await store.setup()

        app.state.pool = pool
        app.state.store = store
        app.state.agent = build_agent_graph(checkpointer=checkpointer, store=store)

        yield


app = FastAPI(title="LangGraph Enterprise Agent MVP", version="1.0.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ================= 请求与响应模型 =================
class ChatRequest(BaseModel):
    user_id: str = Field(..., description="用户唯一标识，用于隔离长期记忆")
    thread_id: str = Field(..., description="会话线程标识，用于隔离短期对话上下文")
    message: str = Field(..., min_length=1, description="用户输入内容")


class ChatResponse(BaseModel):
    reply: str
    recalled_memories: list[str]
    thread_id: str
    trace_id: str | None = None


class MemoryItem(BaseModel):
    key: str
    value: dict[str, Any]


# ================= API 路由 =================
@app.get("/api/v1/health")
async def health() -> dict[str, str]:
    """健康检查：供前端探活与容器就绪探测使用。"""
    return {"status": "ok", "version": app.version}


@app.post("/api/v1/chat", response_model=ChatResponse)
async def chat(payload: ChatRequest, request: Request):
    agent = request.app.state.agent

    # 构建 Langfuse 全链路追踪 Handler；v5 通过运行元数据绑定 user_id / session_id
    callbacks = []
    langfuse_handler = None
    if settings.langfuse_public_key and settings.langfuse_secret_key:
        langfuse_handler = CallbackHandler()
        callbacks.append(langfuse_handler)

    config = {
        "configurable": {
            "thread_id": payload.thread_id,
            "user_id": payload.user_id,
        },
        "callbacks": callbacks,
        "metadata": {
            "langfuse_user_id": payload.user_id,
            "langfuse_session_id": payload.thread_id,
            "langfuse_tags": ["langgraph-mvp"],
        },
    }

    try:
        result = await agent.ainvoke(
            {"messages": [HumanMessage(content=payload.message)]},
            config=config,
        )
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Agent 执行失败: {exc}") from exc

    # 立即刷新导出，确保本地演示时 Langfuse UI 的 Tracing 页面马上可见
    # 商业项目中此处应该通过后台任务完成追踪数据的落盘
    if langfuse_handler:
        get_client().flush()

    # 根 Span 开始后 trace_id 才会生成，需在 invoke 完成后读取
    trace_id = langfuse_handler.last_trace_id if langfuse_handler else None
    final_message = result["messages"][-1]
    return ChatResponse(
        reply=str(final_message.content),
        recalled_memories=result.get("recalled_memories", []),
        thread_id=payload.thread_id,
        trace_id=trace_id,
    )


@app.get("/api/v1/memories/{user_id}", response_model=list[MemoryItem])
async def list_user_memories(user_id: str, request: Request, query: str | None = None):
    """查看或语义检索指定用户的长期记忆库。"""
    store: AsyncPostgresStore = request.app.state.store
    namespace = ("memories", user_id)
    items = await store.asearch(namespace, query=query, limit=20)
    return [MemoryItem(key=item.key, value=item.value) for item in items]


@app.delete("/api/v1/memories/{user_id}/{memory_key}")
async def delete_user_memory(user_id: str, memory_key: str, request: Request):
    """删除指定用户的某条长期记忆（支持记忆纠偏）。"""
    store: AsyncPostgresStore = request.app.state.store
    await store.adelete(("memories", user_id), memory_key)
    return {"status": "deleted", "key": memory_key}


# 托管前端单页应用：直接访问 http://localhost:8000/ 即可打开（同源，无跨域问题）
FRONTEND_DIR = Path(__file__).resolve().parent.parent / "frontend"
if FRONTEND_DIR.is_dir():
    app.mount("/", StaticFiles(directory=FRONTEND_DIR, html=True), name="frontend")


if __name__ == '__main__':
    uvicorn.run(app, host="localhost", port=8000)
