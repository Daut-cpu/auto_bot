"""Журнал действий администратора (раздел 16): без ПД — только хэш затронутого пользователя."""
from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AdminAuditLog
from app.privacy import uid_hash


async def log_admin_action(
    session: AsyncSession,
    action: str,
    target_telegram_id: int | None = None,
    result: str = "ok",
    details: str | None = None,
) -> None:
    session.add(
        AdminAuditLog(
            action=action[:64],
            target_user_hash=uid_hash(target_telegram_id) if target_telegram_id else None,
            result=result[:32],
            details=(details or "")[:500] or None,
        )
    )
