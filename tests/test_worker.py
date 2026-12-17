import asyncio
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import httpx
from sqlalchemy import select

import app.worker_main as wm
from app.db.models import ExchangeRate, Listing, ParserRun, Source
from app.parsers.base import BaseParser, ParseResult
from app.services import currency
from tests.test_ingest import raw


class OkParser(BaseParser):
    code = "abkhazrealty"
    domains = ["abkhazrealty.com"]

    async def collect(self, need_details):
        return ParseResult(listings=[raw("1"), raw("2")], complete=True)

    def extract_id(self, url):
        return None


class BrokenParser(BaseParser):
    code = "abkhaz_auto"

    async def collect(self, need_details):
        raise RuntimeError("layout changed")

    def extract_id(self, url):
        return None


async def test_parsers_are_independent(sm, monkeypatch):
    monkeypatch.setattr(wm, "get_parser_class", lambda code: {"abkhazrealty": OkParser, "abkhaz_auto": BrokenParser}[code])
    alerts = wm.AdminAlerts(None, None)
    async with sm() as s:
        ids = {src.code: src.id for src in (await s.execute(select(Source))).scalars().all()}
    await asyncio.gather(
        wm.run_source(sm, ids["abkhaz_auto"], alerts),
        wm.run_source(sm, ids["abkhazrealty"], alerts),
    )
    async with sm() as s:
        ok = await s.get(Source, ids["abkhazrealty"])
        bad = await s.get(Source, ids["abkhaz_auto"])
        assert ok.last_success_at is not None and ok.last_found == 2 and ok.consecutive_failures == 0
        assert not ok.warmup_mode  # первичная загрузка завершена после полного прохода
        assert bad.consecutive_failures == 1 and "layout changed" in bad.last_error and bad.last_success_at is None
        assert ok.running_since is None and bad.running_since is None
        listings = (await s.execute(select(Listing))).scalars().all()
        assert len(listings) == 2 and all(li.notify_state == "skip" for li in listings)  # прогрев — без рассылки
        runs = {r.source_id: r.ok for r in (await s.execute(select(ParserRun))).scalars().all()}
        assert runs == {ids["abkhazrealty"]: True, ids["abkhaz_auto"]: False}


async def test_scheduler_respects_enabled_and_manual_run(sm, monkeypatch):
    started: list[int] = []

    async def fake_run(sm_, sid, alerts):
        started.append(sid)

    monkeypatch.setattr(wm, "run_source", fake_run)
    async with sm() as s:
        srcs = (await s.execute(select(Source).order_by(Source.id))).scalars().all()
        srcs[0].enabled = False
        srcs[1].enabled = True
        srcs[1].last_run_at = datetime.now(timezone.utc) - timedelta(minutes=1)  # ещё не пора
        await s.commit()
        ids = [x.id for x in srcs]
    w = wm.Worker(sm, None, wm.AdminAlerts(None, None))
    await w.schedule_sources()
    await asyncio.sleep(0)
    assert started == []
    async with sm() as s:
        src = await s.get(Source, ids[0])
        src.run_requested_at = datetime.now(timezone.utc)  # ручной запуск из админ-панели
        await s.commit()
    await w.schedule_sources()
    await asyncio.sleep(0)
    assert started == [ids[0]]


async def test_currency_fetch_and_conversion(sm):
    def handler(request):
        return httpx.Response(200, json={"Valute": {"USD": {"Value": 90.5, "Nominal": 1}, "EUR": {"Value": 98.0, "Nominal": 1}}})

    async with sm() as s:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            rates = await currency.fetch_rates(s, client)
        assert rates["USD"] == Decimal("90.5")
        li = Listing(price_original=Decimal(1000), currency="USD")
        await currency.convert_listing(s, li)
        assert li.price_rub == Decimal(90500) and li.rate_used == Decimal("90.5") and li.rate_fetched_at
        # курс старше 3 суток не используется → цена не проходит ценовой фильтр
        for r in (await s.execute(select(ExchangeRate))).scalars().all():
            r.fetched_at = datetime.now(timezone.utc) - timedelta(days=4)
        await s.flush()
        await currency.convert_listing(s, li)
        assert li.price_rub is None
