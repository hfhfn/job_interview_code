from functools import lru_cache
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):

    model_config = SettingsConfigDict(
        env_file=".env",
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

    cors_origins: str = (
        "http://localhost:18080,http://127.0.0.1:18080,"
        "http://localhost:5173,http://127.0.0.1:5173"
    )

    @property
    def cors_origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
