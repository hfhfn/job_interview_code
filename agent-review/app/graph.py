import uuid
from datetime import datetime, timezone
from typing import Annotated, Literal

from langchain_core.messages import AnyMessage, HumanMessage, SystemMessage
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import tool
from langchain_openai import ChatOpenAI
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.prebuilt import ToolNode
from langgraph.store.base import BaseStore
from langgraph.store.postgres.aio import AsyncPostgresStore
from pydantic import BaseModel, Field
from typing_extensions import TypedDict

from app.config import get_settings

settings = get_settings()


# ================= 1. 状态与结构化记忆定义 =================
class AgentState(TypedDict):
    messages: Annotated[list[AnyMessage], add_messages]
    recalled_memories: list[str]


class ExtractedMemory(BaseModel):
    should_save: bool = Field(description="当前对话是否包含值得长期跨会话保存的用户画像、偏好、技术栈或重要约束")
    memory_content: str = Field(default="", description="提炼后的客观事实陈述，例如：'用户主要使用 Python 3.12 和 FastAPI 进行后端开发'")
    category: Literal["preference", "tech_stack", "project_context", "other"] = Field(default="other")


# ================= 2. 业务工具定义 =================
@tool
def query_service_health(service_name: str) -> str:
    """查询指定微服务的当前运行健康状态与延迟指标。"""
    mock_status = {
        "auth-service": "Healthy | P99: 18ms | CPU: 24%",
        "rag-pipeline": "Healthy | P99: 145ms | VectorDB: Connected",
        "billing-worker": "Degraded | P99: 890ms | Queue Backlog: 1,240",
    }
    return mock_status.get(
        service_name.lower(),
        f"未找到服务 '{service_name}'，可用服务列表: {', '.join(mock_status.keys())}",
    )


TOOLS = [query_service_health]


# ================= 3. LLM 初始化 =================
def _get_llm() -> ChatOpenAI:
    return ChatOpenAI(
        api_key=settings.llm_api_key,
        base_url=settings.llm_base_url,
        model=settings.chat_model,
        temperature=0.2,
    )


# ================= 4. LangGraph 节点编排 =================
async def recall_memories(state: AgentState, config: RunnableConfig, *, store: BaseStore) -> dict:
    """检索当前用户的长期语义记忆。"""
    user_id = config.get("configurable", {}).get("user_id")
    if not user_id:
        return {"recalled_memories": []}

    # 获取最新一条用户消息作为语义检索 Query
    last_user_msg = next(
        (m.content for m in reversed(state["messages"]) if isinstance(m, HumanMessage)),
        "",
    )
    if not last_user_msg:
        return {"recalled_memories": []}

    namespace = ("memories", user_id)
    results = await store.asearch(namespace, query=str(last_user_msg), limit=5)
    memories = [item.value["content"] for item in results if "content" in item.value]
    return {"recalled_memories": memories}


async def call_agent(state: AgentState) -> dict:
    """核心推理节点：融合长期记忆上下文与工具调用能力。"""
    llm_with_tools = _get_llm().bind_tools(TOOLS)

    memory_block = (
        "\n".join(f"- {m}" for m in state.get("recalled_memories", []))
        if state.get("recalled_memories")
        else "暂无历史长期记忆。"
    )

    system_prompt = SystemMessage(
        content=(
            "你是一个严谨、高效的高级技术架构顾问。\n"
            "以下是关于当前用户的跨会话长期记忆，请在回答时自然地参考这些背景约束，不要生硬复述：\n"
            f"{memory_block}"
        )
    )

    response = await llm_with_tools.ainvoke([system_prompt, *state["messages"]])
    return {"messages": [response]}


def should_continue(state: AgentState) -> Literal["tools", "memorize"]:
    """路由判断：若产生工具调用则进入工具节点，否则进入记忆沉淀节点。"""
    last_message = state["messages"][-1]
    if getattr(last_message, "tool_calls", None):
        return "tools"
    return "memorize"


async def extract_and_save_memory(state: AgentState, config: RunnableConfig, *, store: BaseStore) -> dict:
    """长期记忆提取与持久化节点。"""
    user_id = config.get("configurable", {}).get("user_id")
    if not user_id:
        return {}

    # 仅截取最近 4 条消息进行增量特征提取，降低 Token 开销
    recent_messages = state["messages"][-4:]
    extractor = _get_llm().with_structured_output(ExtractedMemory)

    extraction_prompt = [
        SystemMessage(
            content=(
                "分析以下对话片段，判断用户是否透露了长期有效的信息（如技术栈选型、编码规范偏好、架构约束、业务目标）。\n"
                "忽略一次性闲聊或纯临时性指令。"
            )
        ),
        *recent_messages,
    ]

    try:
        result: ExtractedMemory = await extractor.ainvoke(extraction_prompt)
        if result.should_save and result.memory_content.strip():
            namespace = ("memories", user_id)
            memory_id = str(uuid.uuid4())
            await store.aput(
                namespace,
                memory_id,
                {
                    "content": result.memory_content.strip(),
                    "category": result.category,
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                },
            )
    except Exception:
        # 记忆提取属于旁路增强能力，异常不应阻断主对话返回
        pass

    return {}


# ================= 5. 图构建工厂 =================
def build_agent_graph(checkpointer: AsyncPostgresSaver, store: AsyncPostgresStore):
    workflow = StateGraph(AgentState)

    workflow.add_node("recall", recall_memories)
    workflow.add_node("agent", call_agent)
    workflow.add_node("tools", ToolNode(TOOLS))
    workflow.add_node("memorize", extract_and_save_memory)

    workflow.add_edge(START, "recall")
    workflow.add_edge("recall", "agent")
    workflow.add_conditional_edges("agent", should_continue, {"tools": "tools", "memorize": "memorize"})
    workflow.add_edge("tools", "agent")
    workflow.add_edge("memorize", END)

    return workflow.compile(checkpointer=checkpointer, store=store)
