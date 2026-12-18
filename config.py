from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=BASE_DIR / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # Telegram
    bot_token: str
    admin_chat_id: int = 0

    # AI (OpenAI-совместимый API)
    openai_api_key: str
    openai_base_url: str = "https://api.openai.com/v1"
    openai_model: str = "gpt-4o-mini"

    # Google Sheets
    google_sheets_id: str = ""
    google_credentials_path: str = "credentials.json"

    # База данных SQLite
    db_path: str = "data/bot.db"

    # Логирование
    log_level: str = "INFO"


settings = Settings()