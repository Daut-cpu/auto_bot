"""Псевдонимизация и маскирование для логов и журналов (разделы 15.2, 16)."""
from __future__ import annotations

import hashlib
import hmac
import logging
import os
import re
from logging.handlers import TimedRotatingFileHandler

from app.config import get_settings


def uid_hash(telegram_id: int | str) -> str:
    """Необратимый хэш Telegram ID с секретной солью — только для корреляции."""
    key = get_settings().hash_salt.get_secret_value().encode()
    return hmac.new(key, str(telegram_id).encode(), hashlib.sha256).hexdigest()[:24]


_TOKEN_RE = re.compile(r"\b\d{6,12}:[A-Za-z0-9_-]{30,}\b")
_PHONE_RE = re.compile(r"\+?\d[\d\s()\-]{8,}\d")
_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_LONG_NUM_RE = re.compile(r"\b\d{7,}\b")  # Telegram ID / chat_id и прочие длинные числа


def redact(text: str) -> str:
    text = _TOKEN_RE.sub("<token>", text)
    text = _EMAIL_RE.sub("<email>", text)
    text = _PHONE_RE.sub("<num>", text)
    text = _LONG_NUM_RE.sub("<num>", text)
    return text


class RedactingFilter(logging.Filter):
    """Удаляет из записей лога токены, телефоны, email и длинные числа (Telegram ID)."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
        except Exception:  # pragma: no cover
            return True
        record.msg = redact(msg)
        record.args = ()
        if record.exc_info and record.exc_info[1] is not None:
            # Текст исключения тоже может содержать chat_id — форматируем и маскируем.
            exc_text = logging.Formatter().formatException(record.exc_info)
            record.msg = f"{record.msg}\n{redact(exc_text)}"
            record.exc_info = None
            record.exc_text = None
        return True


def setup_logging(service: str) -> None:
    s = get_settings()
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    root = logging.getLogger()
    root.setLevel(s.log_level.upper())
    root.handlers.clear()

    handlers: list[logging.Handler] = [logging.StreamHandler()]
    if s.log_dir:
        os.makedirs(s.log_dir, exist_ok=True)
        # Ротация ежедневно, хранение 14 дней (раздел 15.2).
        handlers.append(
            TimedRotatingFileHandler(
                os.path.join(s.log_dir, f"{service}.log"),
                when="midnight",
                backupCount=14,
                encoding="utf-8",
            )
        )
    for h in handlers:
        h.setFormatter(fmt)
        h.addFilter(RedactingFilter())
        root.addHandler(h)

    # aiogram при DEBUG/INFO пишет детали апдейтов — ограничиваем.
    logging.getLogger("aiogram.event").setLevel(logging.WARNING)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("sqlalchemy.engine").setLevel(logging.WARNING)
