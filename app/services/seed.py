"""Идемпотентное наполнение справочников при запуске."""
from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Location, Source, VehicleCatalog
from app.parsers.registry import PARSERS
from app.processing.locations import CITY, DISTRICT, SEED_CITIES, SEED_DISTRICTS, VILLAGE
from app.processing.vehicles import SEED_MAKES


async def seed_all(session: AsyncSession) -> None:
    for code, cls in PARSERS.items():
        exists = (await session.execute(select(Source.id).where(Source.code == code))).scalar_one_or_none()
        if exists is None:
            session.add(Source(
                code=code, name=cls.name, enabled=True, warmup_mode=True,
                interval_minutes=cls.default_interval_minutes, domains=list(cls.domains),
                photo_domains=list(cls.photo_domains or cls.domains), config={},
            ))

    if not (await session.execute(select(func.count(Location.id)))).scalar_one():
        order = 0
        for name, syn in SEED_CITIES:
            order += 1
            session.add(Location(name=name, kind=CITY, synonyms=syn, sort_order=order))
        for dname, dsyn, villages in SEED_DISTRICTS:
            order += 1
            d = Location(name=dname, kind=DISTRICT, synonyms=dsyn, sort_order=order)
            session.add(d)
            await session.flush()
            for i, (vname, vsyn) in enumerate(villages):
                session.add(Location(name=vname, kind=VILLAGE, synonyms=vsyn, parent_id=d.id, sort_order=i))

    for make in SEED_MAKES:
        await session.execute(insert(VehicleCatalog).values(make=make, model="").on_conflict_do_nothing())
    await session.commit()
