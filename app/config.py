from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # MFC
    mfc_base_url: str = "http://mfc-back:8081/api"
    mfc_email: str = ""
    mfc_password: str = ""
    mfc_timeout: float = 15.0

    # Ollama
    ollama_base_url: str = "http://ollama:11434"
    ollama_model: str = "qwen2.5:1.5b-instruct"
    ollama_timeout: float = 120.0
    ollama_num_ctx: int = 4096
    ollama_num_predict: int = 256
    ollama_keep_alive: str = "5m"

    # Telegram bot
    telegram_bot_token: str = ""
    telegram_allowed_chat_ids: str = ""
    bot_api_url: str = "http://mfc-api:8000"
    bot_poll_timeout: int = 30
    bot_offset_file: str = "/data/bot_offset.txt"

    # API
    bot_api_key: str = ""

    # App
    database_path: str = "/data/mfc_bot.db"
    timezone: str = "America/Sao_Paulo"
    auto_create_category: bool = True
    max_list_results: int = 100

    @property
    def allowed_chat_ids(self) -> set[str]:
        return {
            item.strip()
            for item in self.telegram_allowed_chat_ids.split(",")
            if item.strip()
        }


@lru_cache
def get_settings() -> Settings:
    return Settings()
