from __future__ import annotations

import os

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

os.environ.setdefault("HASH_SALT", "test-salt")
os.environ.setdefault("ADMIN_TELEGRAM_ID", "999000999")
os.environ.setdefault("LOG_DIR", "")

from app.db.models import Base  # noqa: E402
from app.processing.locations import (  # noqa: E402
    CITY, DISTRICT, SEED_CITIES, SEED_DISTRICTS, VILLAGE, LocationEntry, LocationResolver,
)

TEST_DB = os.environ.get("TEST_DATABASE_URL", "postgresql+asyncpg://postgres@localhost:5432/bot_test")


@pytest.fixture(scope="session")
def resolver() -> LocationResolver:
    entries, i = [], 0
    for name, syn in SEED_CITIES:
        i += 1
        entries.append(LocationEntry(i, name, CITY, None, syn))
    for dname, dsyn, villages in SEED_DISTRICTS:
        i += 1
        did = i
        entries.append(LocationEntry(did, dname, DISTRICT, None, dsyn))
        for vname, vsyn in villages:
            i += 1
            entries.append(LocationEntry(i, vname, VILLAGE, did, vsyn))
    return LocationResolver(entries)


@pytest_asyncio.fixture(scope="session")
async def engine():
    eng = create_async_engine(TEST_DB)
    try:
        async with eng.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)
            await conn.run_sync(Base.metadata.create_all)
    except Exception as e:  # pragma: no cover
        pytest.skip(f"PostgreSQL недоступен: {e}")
    yield eng
    await eng.dispose()


@pytest_asyncio.fixture
async def sm(engine):
    from app.services import reference
    from app.services import settings as st
    from app.services.seed import seed_all

    async with engine.begin() as conn:
        tables = ", ".join(t.name for t in Base.metadata.sorted_tables)
        await conn.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as s:
        await seed_all(s)
    st.invalidate()
    reference.invalidate_locations()
    return maker
