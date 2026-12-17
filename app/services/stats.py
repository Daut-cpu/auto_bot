"""Агрегированная статистика для админ-панели (без раскрытия идентификаторов)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    Listing,
    ListingRegistry,
    ListingStatus,
    Notification,
    NotificationStatus,
    ParserRun,
    Role,
    Source,
    UnrecognizedLocation,
    User,
    UserStatus,
)
from app.parsers.html_utils import MSK

CAT_LABELS = {"auto": "Авто", "property_sale": "Продажа недв.", "property_rent": "Аренда недв."}


async def _count(session: AsyncSession, stmt) -> int:
    return int((await session.execute(stmt)).scalar_one() or 0)


async def collect(session: AsyncSession) -> str:
    now = datetime.now(timezone.utc)
    today = datetime.now(MSK).replace(hour=0, minute=0, second=0, microsecond=0)
    total = await _count(session, select(func.count(User.id)))
    reg = {d: await _count(session, select(func.count(User.id)).where(User.created_at >= now - timedelta(days=d))) for d in (1, 7, 30)}
    by_status = dict((await session.execute(select(User.status, func.count(User.id)).group_by(User.status))).all())
    by_role = dict((await session.execute(select(User.role, func.count(User.id)).group_by(User.role))).all())
    lines = [
        "<b>📊 Статистика</b>",
        f"Аккаунтов: {total} (за 24ч: +{reg[1]}, 7 дн: +{reg[7]}, 30 дн: +{reg[30]})",
        f"Активных: {by_status.get(UserStatus.ACTIVE, 0)}, заблокированы админом: {by_status.get(UserStatus.BLOCKED_BY_ADMIN, 0)}, "
        f"заблокировали бота: {by_status.get(UserStatus.BOT_BLOCKED_BY_USER, 0)}",
        f"FREE: {by_role.get(Role.FREE, 0)}, PREMIUM: {by_role.get(Role.PREMIUM, 0)}",
        "",
        "<b>Активные объявления</b>",
    ]
    rows = (
        await session.execute(
            select(Source.name, Listing.category, func.count(Listing.id))
            .join(Source, Source.id == Listing.source_id)
            .where(Listing.status == ListingStatus.ACTIVE)
            .group_by(Source.name, Listing.category)
            .order_by(Source.name)
        )
    ).all()
    for name, cat, cnt in rows:
        lines.append(f"• {name} — {CAT_LABELS.get(cat, cat)}: {cnt}")
    if not rows:
        lines.append("• нет")
    new_today = await _count(session, select(func.count(ListingRegistry.id)).where(ListingRegistry.first_seen_at >= today))
    sent = await _count(session, select(func.count(Notification.id)).where(Notification.status == NotificationStatus.SENT, Notification.sent_at >= today))
    failed = await _count(session, select(func.count(Notification.id)).where(Notification.status == NotificationStatus.FAILED, Notification.created_at >= today))
    no_photo = await _count(session, select(func.count(Notification.id)).where(Notification.without_photo.is_(True), Notification.sent_at >= today))
    queue = await _count(session, select(func.count(Notification.id)).where(Notification.status == NotificationStatus.PENDING))
    parser_err = (
        await session.execute(
            select(Source.name, func.count(ParserRun.id))
            .join(Source, Source.id == ParserRun.source_id)
            .where(ParserRun.ok.is_(False), ParserRun.started_at >= now - timedelta(days=1))
            .group_by(Source.name)
        )
    ).all()
    unrec = await _count(session, select(func.count(UnrecognizedLocation.raw)))
    lines += [
        "",
        f"Новых объявлений сегодня: {new_today}",
        f"Уведомлений отправлено сегодня: {sent}, ошибок: {failed}, без фото: {no_photo}, в очереди: {queue}",
        "Ошибки парсеров за 24ч: " + (", ".join(f"{n}: {c}" for n, c in parser_err) if parser_err else "нет"),
        f"Нераспознанных локаций: {unrec}",
    ]
    return "\n".join(lines)
