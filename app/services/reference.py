"""Загрузка и кэш справочников (локации, марки)."""
from __future__ import annotations

import time

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Location, VehicleCatalog
from app.processing.locations import LocationEntry, LocationResolver

_resolver: LocationResolver | None = None
_resolver_at = 0.0
_TTL = 60.0


async def get_resolver(session: AsyncSession, force: bool = False) -> LocationResolver:
    global _resolver, _resolver_at
    if _resolver is None or force or time.monotonic() - _resolver_at > _TTL:
        rows = (await session.execute(select(Location).where(Location.is_active.is_(True)).order_by(Location.sort_order, Location.name))).scalars().all()
        _resolver = LocationResolver(
            [LocationEntry(r.id, r.name, r.kind, r.parent_id, list(r.synonyms or [])) for r in rows]
        )
        _resolver_at = time.monotonic()
    return _resolver


def invalidate_locations() -> None:
    global _resolver_at
    _resolver_at = 0.0


async def known_makes(session: AsyncSession) -> list[str]:
    rows = (await session.execute(select(VehicleCatalog.make).where(VehicleCatalog.model == "").order_by(VehicleCatalog.make))).scalars().all()
    return list(rows)


async def models_for(session: AsyncSession, make: str) -> list[str]:
    rows = (
        await session.execute(
            select(VehicleCatalog.model).where(VehicleCatalog.make == make, VehicleCatalog.model != "").order_by(VehicleCatalog.model)
        )
    ).scalars().all()
    return list(rows)
