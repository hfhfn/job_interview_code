from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

# .env 固定放在项目根目录（app 的上一级），避免受启动时工作目录影响
_ENV_FILE = Path(__file__).resolve().parent.parent / ".env"


class Settings(BaseSettings):

    model_config = SettingsConfigDict(
        env_file=str(_ENV_FILE),
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # ---------- LLM（DeepSeek，OpenAI 兼容接口）----------
    llm_api_key: str
    llm_base_url: str = "https://api.deepseek.com"
    chat_model: str = "deepseek-flash"

    # ---------- 嵌入模型 ----------
    # siliconflow：默认，走 OpenAI 兼容的远程接口
    # ollama：本地离线方案，需先 ollama pull bge-m3
    embedding_provider: str = "siliconflow"
    embedding_dims: int = 1024

    # SiliconFlow（OpenAI 兼容）
    embedding_api_key: str = ""
    embedding_base_url: str = "https://api.siliconflow.cn/v1"
    embedding_model: str = "BAAI/bge-m3"

    # Ollama（本地，保留作为可选项）
    ollama_base_url: str = "http://localhost:11434"
    ollama_embedding_model: str = "bge-m3"

    # ---------- 基础设施 ----------
    database_url: str = "postgresql://postgres:postgres_password@localhost:15432/agent_db"

    langfuse_public_key: str = ""
    langfuse_secret_key: str = ""
    langfuse_host: str = "http://localhost:13000"

    # ---------- Langfuse 生产化配置 ----------
    # 环境标签：在 Langfuse UI 里按 environment 过滤（development / staging / production）
    langfuse_environment: str = "development"
    # 版本标签：建议填 git commit sha，便于定位「哪个版本引入的问题」
    langfuse_release: str = "local-dev"
    # 采样率 0.0~1.0：生产建议 0.1~0.2，避免 ClickHouse 存储与成本膨胀。
    # 注意：错误/超时的请求会在代码里强制上报，不受此限制。
    langfuse_sample_rate: float = 1.0
    # 是否按北京时间自动判定 DeepSeek 高峰/空闲时段，并写入请求 metadata。
    # 高峰时段价格是空闲时段的 2 倍，开启后成本估算更准确。
    deepseek_peak_pricing: bool = True

    cors_origins: str = (
        "http://localhost:18082,http://127.0.0.1:18082,"
        "http://localhost:5173,http://127.0.0.1:5173"
    )

    @property
    def cors_origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
