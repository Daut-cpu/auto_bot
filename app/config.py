"""Конфигурация из переменных окружения (секреты не хранятся в коде, раздел 15.3)."""
from __future__ import annotations

from functools import lru_cache

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    bot_token: SecretStr = Field(default=SecretStr(""), alias="BOT_TOKEN")
    admin_telegram_id: int = Field(default=0, alias="ADMIN_TELEGRAM_ID")

    database_url: str = Field(
        default="postgresql+asyncpg://bot:bot@localhost:5432/bot", alias="DATABASE_URL"
    )
    redis_url: str = Field(default="redis://localhost:6379/0", alias="REDIS_URL")

    # Секретная соль для необратимого хэширования Telegram ID в логах/журналах.
    hash_salt: SecretStr = Field(default=SecretStr("change-me"), alias="HASH_SALT")

    # Webhook (необязательно). Если WEBHOOK_BASE_URL пуст — используется long polling.
    webhook_base_url: str = Field(default="", alias="WEBHOOK_BASE_URL")
    webhook_path: str = Field(default="/tg/webhook", alias="WEBHOOK_PATH")
    webhook_secret: SecretStr = Field(default=SecretStr(""), alias="WEBHOOK_SECRET")
    webhook_host: str = Field(default="0.0.0.0", alias="WEBHOOK_HOST")
    webhook_port: int = Field(default=8080, alias="WEBHOOK_PORT")

    log_level: str = Field(default="INFO", alias="LOG_LEVEL")
    log_dir: str = Field(default="logs", alias="LOG_DIR")

    http_user_agent: str = Field(
        default="AbkhaziaListingsBot/1.0 (+aggregator; contact via site owner agreement)",
        alias="HTTP_USER_AGENT",
    )

    @field_validator("admin_telegram_id", "webhook_port", mode="before")
    @classmethod
    def _empty_int(cls, v, info):
        """Пустая строка в .env (например «ADMIN_TELEGRAM_ID=») — значение по умолчанию, а не ошибка запуска."""
        if isinstance(v, str):
            v = v.strip()
            if v == "":
                return cls.model_fields[info.field_name].default
            if not v.lstrip("-").isdigit():
                raise ValueError(f"{info.field_name.upper()} должен быть числом, получено: {v[:20]!r}")
        return v


@lru_cache
def get_settings() -> Settings:
    return Settings()
