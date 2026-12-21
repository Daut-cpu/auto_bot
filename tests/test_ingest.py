from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, func, select

from app.db.models import Listing, ListingRegistry, NotifyState, Source
from app.parsers.base import BaseParser, ParseResult, RawListing
from app.services.ingest import ingest, load_index

NOW = datetime.now(timezone.utc)


def raw(ext="1", title="2-комнатная квартира в Гагре", price="5 000 000 ₽", loaded=True, sold=False):
    return RawListing(
        url=f"https://abkhazrealty.com/object/{ext}-kv/", category="property", external_id=ext, title=title,
        price_text=price, attrs={"Город": "Гагра"}, details_loaded=loaded, sold=sold,
    )


async def _source(s, warmup=False) -> Source:
    src = (await s.execute(select(Source).where(Source.code == "abkhazrealty"))).scalar_one()
    src.warmup_mode = warmup
    return src


async def run(s, src, listings, complete=True, gone=None, now=None):
    idx = await load_index(s, src.id)
    stats = await ingest(s, src, ParseResult(listings=listings, complete=complete, gone_urls=gone or []), idx, now=now or NOW)
    await s.commit()
    return stats


async def count(s, model):
    return (await s.execute(select(func.count()).select_from(model))).scalar_one()


async def test_new_listing_and_repeat_pass(sm):
    async with sm() as s:
        src = await _source(s)
        st1 = await run(s, src, [raw("1"), raw("2")])
        assert st1.new == 2 and len(st1.new_listing_ids) == 2
        st2 = await run(s, src, [raw("1"), raw("2")])
        assert st2.new == 0 and st2.new_listing_ids == []
        assert await count(s, Listing) == 2 and await count(s, ListingRegistry) == 2
        li = (await s.execute(select(Listing).where(Listing.external_id == "1"))).scalar_one()
        assert li.category == "property_sale" and li.notify_state == NotifyState.PENDING
        assert li.price_rub == 5000000 and li.published_at is None


async def test_price_change_updates_existing(sm):
    async with sm() as s:
        src = await _source(s)
        await run(s, src, [raw("1")])
        st = await run(s, src, [raw("1", price="4 500 000 ₽")])
        assert st.updated == 1 and st.new == 0
        li = (await s.execute(select(Listing))).scalar_one()
        assert li.price_rub == 4500000


async def test_warmup_does_not_notify(sm):
    async with sm() as s:
        src = await _source(s, warmup=True)
        st = await run(s, src, [raw("1")])
        assert st.new_listing_ids == []
        li = (await s.execute(select(Listing))).scalar_one()
        assert li.notify_state == NotifyState.SKIP


async def test_reappearing_after_content_deletion_is_not_new(sm):
    async with sm() as s:
        src = await _source(s)
        await run(s, src, [raw("1")])
        first_seen = (await s.execute(select(ListingRegistry.first_seen_at))).scalar_one()
        await s.execute(delete(Listing))  # контент удалён очисткой, реестр остался
        await s.commit()
        st = await run(s, src, [raw("1")])
        assert st.new == 0 and st.new_listing_ids == []
        li = (await s.execute(select(Listing))).scalar_one()
        assert li.notify_state == NotifyState.SKIP
        assert li.first_seen_at == first_seen


async def test_expired_content_not_restored(sm):
    async with sm() as s:
        src = await _source(s)
        old = NOW - timedelta(days=100)
        await run(s, src, [raw("1")], now=old)
        await s.execute(delete(Listing))
        await s.commit()
        await run(s, src, [raw("1")])
        assert await count(s, Listing) == 0
        reg = (await s.execute(select(ListingRegistry))).scalar_one()
        assert reg.last_seen_at > old + timedelta(days=99)


async def test_missed_passes_remove_and_incomplete_pass_does_not(sm):
    async with sm() as s:
        src = await _source(s)
        await run(s, src, [raw("1"), raw("2")])
        for _ in range(5):
            await run(s, src, [raw("1")], complete=False)
        li2 = (await s.execute(select(Listing).where(Listing.external_id == "2"))).scalar_one()
        assert li2.status == "active"
        for _ in range(3):
            await run(s, src, [raw("1")])
        await s.refresh(li2)
        assert li2.status == "removed" and li2.removed_at is not None


async def test_sold_and_404(sm):
    async with sm() as s:
        src = await _source(s)
        await run(s, src, [raw("1"), raw("2")])
        await run(s, src, [raw("1", sold=True), raw("2")], gone=["https://abkhazrealty.com/object/2-kv/"])
        statuses = dict((await s.execute(select(Listing.external_id, Listing.status))).all())
        assert statuses == {"1": "removed", "2": "removed"}


async def test_deferred_details_not_created(sm):
    async with sm() as s:
        src = await _source(s)
        r = raw("9", loaded=False)
        r.hints["details_deferred"] = "1"
        st = await run(s, src, [r])
        assert st.new == 0 and await count(s, Listing) == 0 and await count(s, ListingRegistry) == 0


async def test_list_signature_controls_detail_refresh(sm):
    from app.services.ingest import make_need_details

    async with sm() as s:
        src = await _source(s)
        r = raw("1")
        r.list_signature = "sig-a"
        await run(s, src, [r])
        idx = await load_index(s, src.id)
        need = make_need_details(idx, 90, NOW)
        same = raw("1", loaded=False)
        same.list_signature = "sig-a"
        changed = raw("1", loaded=False)
        changed.list_signature = "sig-b"
        assert need(same) is False  # выдача не изменилась — карточку не перезагружаем
        assert need(changed) is True  # цена/заголовок в выдаче изменились
        assert need(raw("999", loaded=False)) is True  # новое объявление


async def test_old_published_listing_is_not_notified(sm):
    """«Поднятое» на сайте старое объявление впервые попало к нам — в поиск да, в рассылку нет."""


    async with sm() as s:
        src = await _source(s)
        src.warmup_mode = False
        old = raw("501")
        old.published_at = datetime.now(timezone.utc) - timedelta(days=30)
        fresh = raw("502")
        fresh.published_at = datetime.now(timezone.utc) - timedelta(hours=1)
        stats = await ingest(s, src, ParseResult(listings=[old, fresh]), await load_index(s, src.id))
        states = {li.external_id: li.notify_state for li in (await s.execute(select(Listing))).scalars().all()}
        assert states == {"501": "skip", "502": "pending"} and len(stats.new_listing_ids) == 1


async def test_flood_guard_stops_mass_notification(sm):
    from app.services import settings as st
    from app.services.ingest import run_parser

    class Many(BaseParser):
        code = "abkhazrealty"

        async def collect(self, need_details):
            await self.on_batch([raw(str(i)) for i in range(1, 4)])
            return ParseResult(listings=[raw(str(i)) for i in range(1, 9)], complete=False)

        def extract_id(self, url):
            return None

    async with sm() as s:
        await st.set_value(s, "max_new_notify_per_pass", "5")
        src = await _source(s)
        src.warmup_mode = False
        _res, stats = await run_parser(s, src, Many(None, {}))
        await s.commit()
        states = [li.notify_state for li in (await s.execute(select(Listing))).scalars().all()]
    assert stats.flood_guard and len(states) == 8 and set(states) == {"skip"}
