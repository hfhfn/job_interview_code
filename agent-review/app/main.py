import asyncio
import os
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from langchain_core.messages import HumanMessage
from langchain_openai import OpenAIEmbeddings
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.store.postgres.aio import AsyncPostgresStore
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool
from pydantic import BaseModel, Field

from app.config import get_settings

settings = get_settings()

# Windows 默认的 ProactorEventLoop 不被 psycopg 异步驱动支持，
# 必须在导入 psycopg 异步组件前切到 SelectorEventLoop。
if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

# Langfuse v5 的全局 Client 是导入期单例，必须在 `import langfuse` 之前
# 把密钥与地址写入环境变量，否则 Client 会以「无 key」状态初始化并被永久禁用。
os.environ["LANGFUSE_PUBLIC_KEY"] = settings.langfuse_public_key
os.environ["LANGFUSE_SECRET_KEY"] = settings.langfuse_secret_key
os.environ["LANGFUSE_HOST"] = settings.langfuse_host

# 本机若配置了全局代理（如 Clash），访问 localhost 的 Langfuse 也会被代理，
# 导致连接被中断。这里把本地地址补进 NO_PROXY，避免内网请求走代理。
_local_hosts = "localhost,127.0.0.1,::1"
for _key in ("NO_PROXY", "no_proxy"):
    _existing = os.environ.get(_key, "")
    os.environ[_key] = ",".join(filter(None, [_existing, _local_hosts]))

from langfuse import get_client  # noqa: E402
from langfuse.langchain import CallbackHandler  # noqa: E402

from app.graph import build_agent_graph  # noqa: E402


def _build_embeddings():
    """按配置选择嵌入提供方：默认 SiliconFlow，可切回本地 Ollama。"""
    if settings.embedding_provider.lower() == "ollama":
        from langchain_ollama import OllamaEmbeddings

        return OllamaEmbeddings(
            base_url=settings.ollama_base_url,
            model=settings.ollama_embedding_model,
        )

    return OpenAIEmbeddings(
        api_key=settings.embedding_api_key,
        base_url=settings.embedding_base_url,
        model=settings.embedding_model,
        # 部分 OpenAI 兼容服务不支持按 token 自动切分，关闭后按原样发送
        check_embedding_ctx_length=False,
        # 关闭 tiktoken 预检，否则会按 OpenAI 模型名校验而报错
        tiktoken_enabled=False,
    )


@asynccontextmanager
async def lifespan(app: FastAPI):
    embeddings = _build_embeddings()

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
        app.state.checkpointer = checkpointer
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


class ThreadSummary(BaseModel):
    thread_id: str
    user_id: str | None = None
    message_count: int = 0
    last_message: str = ""
    updated_at: str | None = None


class ThreadMessage(BaseModel):
    role: str
    content: str
    tool_calls: list[dict[str, Any]] = []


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
    trace_id = None
    if settings.langfuse_public_key and settings.langfuse_secret_key:
        langfuse_handler = CallbackHandler()
        callbacks.append(langfuse_handler)
        # 预生成 trace_id 并通过元数据下发给 Langfuse，保证响应里的 ID 与 UI 一致
        trace_id = get_client().create_trace_id()

    metadata = {
        "langfuse_user_id": payload.user_id,
        "langfuse_session_id": payload.thread_id,
        "langfuse_tags": ["langgraph-mvp"],
    }
    if trace_id:
        metadata["langfuse_trace_id"] = trace_id

    config = {
        "configurable": {
            "thread_id": payload.thread_id,
            "user_id": payload.user_id,
        },
        "callbacks": callbacks,
        "metadata": metadata,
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


# ================= 会话（thread）历史 =================
def _checkpoint_meta(state) -> tuple[str | None, str | None]:
    """从 checkpoint 中取出 user_id 与更新时间。"""
    meta = getattr(state, "metadata", None) or {}
    cfg = getattr(state, "config", None) or {}
    configurable = cfg.get("configurable", {}) if isinstance(cfg, dict) else {}
    user_id = meta.get("user_id") or configurable.get("user_id")
    checkpoint = getattr(state, "checkpoint", None) or {}
    updated_at = checkpoint.get("ts") or meta.get("updated_at")
    return user_id, updated_at


@app.get("/api/v1/threads", response_model=list[ThreadSummary])
async def list_threads(request: Request, user_id: str | None = None, limit: int = 30):
    """列出已持久化的会话（短期记忆），用于前端会话列表与历史恢复。"""
    checkpointer: AsyncPostgresSaver = request.app.state.checkpointer

    # 直接查询 checkpoints 表获取去重后的 thread_id，避免逐条扫描
    pool: AsyncConnectionPool = request.app.state.pool
    async with pool.connection() as conn:
        if user_id:
            rows = await conn.execute(
                """
                SELECT thread_id, MAX(checkpoint_id) AS latest
                  FROM checkpoints
                 WHERE metadata->>'user_id' = %s
                 GROUP BY thread_id
                 ORDER BY latest DESC
                 LIMIT %s
                """,
                (user_id, limit),
            )
        else:
            rows = await conn.execute(
                """
                SELECT thread_id, MAX(checkpoint_id) AS latest
                  FROM checkpoints
                 GROUP BY thread_id
                 ORDER BY latest DESC
                 LIMIT %s
                """,
                (limit,),
            )
        thread_rows = await rows.fetchall()

    summaries: list[ThreadSummary] = []
    for row in thread_rows:
        thread_id = row["thread_id"]
        state = await checkpointer.aget_tuple({"configurable": {"thread_id": thread_id}})
        if state is None:
            continue
        messages = (state.checkpoint.get("channel_values", {}) or {}).get("messages", []) or []
        text_messages = [m for m in messages if getattr(m, "content", "")]
        last = str(text_messages[-1].content) if text_messages else ""
        uid, updated_at = _checkpoint_meta(state)
        summaries.append(
            ThreadSummary(
                thread_id=thread_id,
                user_id=uid,
                message_count=len(text_messages),
                last_message=last[:80],
                updated_at=updated_at,
            )
        )
    return summaries


@app.get("/api/v1/threads/{thread_id}/messages", response_model=list[ThreadMessage])
async def get_thread_messages(thread_id: str, request: Request):
    """读取指定会话的完整对话历史（从 checkpoint 恢复）。"""
    checkpointer: AsyncPostgresSaver = request.app.state.checkpointer
    state = await checkpointer.aget_tuple({"configurable": {"thread_id": thread_id}})
    if state is None:
        return []

    messages = (state.checkpoint.get("channel_values", {}) or {}).get("messages", []) or []
    result: list[ThreadMessage] = []
    for msg in messages:
        msg_type = getattr(msg, "type", "")
        content = getattr(msg, "content", "")
        if isinstance(content, list):
            # 多模态或分段内容，拼接文本部分
            content = "".join(
                part.get("text", "") if isinstance(part, dict) else str(part) for part in content
            )
        if msg_type == "human":
            role = "user"
        elif msg_type == "ai":
            role = "assistant"
        elif msg_type == "tool":
            role = "tool"
        else:
            role = msg_type or "assistant"

        tool_calls = getattr(msg, "tool_calls", None) or []
        if not str(content).strip() and not tool_calls:
            continue

        result.append(
            ThreadMessage(
                role=role,
                content=str(content),
                tool_calls=[
                    {"name": tc.get("name"), "args": tc.get("args")}
                    for tc in tool_calls
                ],
            )
        )
    return result


@app.delete("/api/v1/threads/{thread_id}")
async def delete_thread(thread_id: str, request: Request):
    """删除指定会话的全部 checkpoint（不影响长期记忆）。"""
    pool: AsyncConnectionPool = request.app.state.pool
    async with pool.connection() as conn:
        await conn.execute("DELETE FROM checkpoint_writes WHERE thread_id = %s", (thread_id,))
        await conn.execute("DELETE FROM checkpoint_blobs WHERE thread_id = %s", (thread_id,))
        await conn.execute("DELETE FROM checkpoints WHERE thread_id = %s", (thread_id,))
    return {"status": "deleted", "thread_id": thread_id}


# 托管前端单页应用：直接访问 http://localhost:18082/ 即可打开（同源，无跨域问题）
FRONTEND_DIR = Path(__file__).resolve().parent.parent / "frontend"
if FRONTEND_DIR.is_dir():
    app.mount("/", StaticFiles(directory=FRONTEND_DIR, html=True), name="frontend")


if __name__ == '__main__':
    # psycopg 异步驱动在 Windows 上要求 SelectorEventLoop，而 uvicorn 的
    # asyncio loop 在 Windows 默认返回 ProactorEventLoop。这里替换 uvicorn 的
    # loop 工厂实现，确保直接 `python -m app.main` 启动时也能正常工作。
    if sys.platform == "win32":
        import selectors

        import uvicorn.loops.asyncio as _uvicorn_asyncio_loop

        _uvicorn_asyncio_loop.asyncio_loop_factory = (
            lambda use_subprocess=False: (
                lambda: asyncio.SelectorEventLoop(selectors.SelectSelector())
            )
        )

    uvicorn.run(app, host="127.0.0.1", port=18082, loop="asyncio")
