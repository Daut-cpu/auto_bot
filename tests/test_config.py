import pytest

from app.config import Settings


def test_empty_int_env_uses_default(monkeypatch):
    monkeypatch.setenv("ADMIN_TELEGRAM_ID", "")
    monkeypatch.setenv("WEBHOOK_PORT", " ")
    s = Settings(_env_file=None)
    assert s.admin_telegram_id == 0
    assert s.webhook_port == 8080


def test_non_numeric_admin_id_is_clear_error(monkeypatch):
    monkeypatch.setenv("ADMIN_TELEGRAM_ID", "@someone")
    with pytest.raises(ValueError, match="ADMIN_TELEGRAM_ID должен быть числом"):
        Settings(_env_file=None)
