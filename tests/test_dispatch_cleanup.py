from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select

from app.db.models import (
    AdminAuditLog,
    DeletionJournal,
    Filter,
    Listing,
    ListingRegistry,
    Notification,
    Source,
    Subscription,
    User,
    UserStatus,
)
from app.services import accounts
from app.services.cleanup import run_cleanup
from app.services.dispatch import find_unsent_matches, match_pending, reserve_notifications
from tests.test_ingest import raw, run

NOW = datetime.now(timezone.utc)


async def _src(s):
    src = (await s.execute(select(Source).where(Source.code == "abkhazrealty"))).scalar_one()
    src.warmup_mode = False
    return src


async def _user(s, tid, **kw):
    u, _ = await accounts.register(s, tid)
    for k, v in kw.items():
        setattr(u, k, v)
    await s.flush()
    return u


async def test_register_idempotent(sm):
    async with sm() as s:
        u1, c1 = await accounts.register(s, 111)
        u2, c2 = await accounts.register(s, 111)
        await s.commit()
        assert c1 and not c2 and u1.id == u2.id and u1.role == "FREE"
        assert (await s.execute(select(func.count(User.id)))).scalar_one() == 1


async def test_match_one_notification_per_user_and_skip_blocked(sm):
    async with sm() as s:
        src = await _src(s)
        u1 = await _user(s, 101)
        u2 = await _user(s, 102, status=UserStatus.BOT_BLOCKED_BY_USER)
        u3 = await _user(s, 103, notifications_enabled=False)
        s.add_all([
            Filter(user_id=u1.id, category="property_sale", params={}),
            Filter(user_id=u1.id, category="property_sale", params={"price_max": 6000000}),
            Filter(user_id=u2.id, category="property_sale", params={}),
            Filter(user_id=u3.id, category="property_sale", params={}),
            Filter(user_id=u1.id, category="auto", params={}),
        ])
        await s.commit()
        await run(s, src, [raw("1")])
        processed, created = await match_pending(s)
        await s.commit()
        assert processed == 1 and created == 1
        notes = (await s.execute(select(Notification))).scalars().all()
        assert [(n.user_id) for n in notes] == [u1.id]
        # повторная обработка очереди не создаёт дублей
        assert await match_pending(s) == (0, 0)


async def test_missing_location_fails_location_filter(sm):
    async with sm() as s:
        src = await _src(s)
        u = await _user(s, 201)
        r = raw("1")
        r.attrs = {}
        r.title = "Квартира"
        s.add(Filter(user_id=u.id, category="property_sale", params={"locations": [1]}))
        await s.commit()
        await run(s, src, [r])
        assert (await match_pending(s))[1] == 0


async def test_initial_search_excludes_sent_and_sorts(sm):
    async with sm() as s:
        src = await _src(s)
        u = await _user(s, 301)
        await run(s, src, [raw("1")], now=NOW - timedelta(days=2))
        await run(s, src, [raw("1"), raw("2")], now=NOW)
        flt = Filter(user_id=u.id, category="property_sale", params={"freshness": "any"})
        s.add(flt)
        await s.commit()
        found = await find_unsent_matches(s, flt)
        assert [li.external_id for li in found] == ["2", "1"]  # сначала самые свежие
        reserved = await reserve_notifications(s, u.id, flt.id, found[:1])
        assert len(reserved) == 1
        again = await reserve_notifications(s, u.id, flt.id, found[:1])
        assert again == []
        await s.commit()
        assert [li.external_id for li in await find_unsent_matches(s, flt)] == ["1"]
        flt.params = {"freshness": "today"}
        found_today = await find_unsent_matches(s, flt)
        assert [li.external_id for li in found_today] == []  # объявление 1 обнаружено 2 дня назад


async def test_delete_account_and_journal(sm):
    async with sm() as s:
        src = await _src(s)
        u = await _user(s, 401)
        s.add(Filter(user_id=u.id, category="property_sale", params={}))
        await accounts.grant_premium(s, u, 3)
        await s.commit()
        await run(s, src, [raw("1")])
        await match_pending(s)
        await s.commit()
        await accounts.delete_account(s, u, None)
        await s.commit()
        for model in (User, Filter, Notification, Subscription):
            assert (await s.execute(select(func.count()).select_from(model))).scalar_one() == 0
        assert (await s.execute(select(func.count(Listing.id)))).scalar_one() == 1  # объявления не затронуты
        j = (await s.execute(select(DeletionJournal))).scalar_one()
        assert j.telegram_id_hash != "401"
        # «восстановление из копии»: пользователь снова появился → журнал удаляет его повторно
        await accounts.register(s, 401)
        await accounts.register(s, 402)
        await s.commit()
        assert await accounts.apply_deletion_journal(s) == 1
        await s.commit()
        assert [t for (t,) in (await s.execute(select(User.telegram_id))).all()] == [402]


async def test_cleanup_retention(sm):
    async with sm() as s:
        src = await _src(s)
        await run(s, src, [raw("old")], now=NOW - timedelta(days=95))        # > 90 дней с first_seen
        await run(s, src, [raw("removed")], now=NOW - timedelta(days=20))
        await run(s, src, [raw("fresh")], now=NOW)
        removed = (await s.execute(select(Listing).where(Listing.external_id == "removed"))).scalar_one()
        removed.status, removed.removed_at = "removed", NOW - timedelta(days=8)
        reg_old = ListingRegistry(source_id=src.id, external_id="ancient", url_hash="x", fingerprint="y",
                                  first_seen_at=NOW - timedelta(days=400), last_seen_at=NOW - timedelta(days=181))
        s.add(reg_old)
        u = await _user(s, 501, status=UserStatus.BOT_BLOCKED_BY_USER, bot_blocked_at=NOW - timedelta(days=181))
        u2 = await _user(s, 502, status=UserStatus.BOT_BLOCKED_BY_USER, bot_blocked_at=NOW - timedelta(days=10))
        s.add(AdminAuditLog(action="x", created_at=NOW - timedelta(days=91)))
        s.add(AdminAuditLog(action="y"))
        s.add(DeletionJournal(telegram_id_hash="h", deleted_at=NOW - timedelta(days=8)))
        await s.commit()
        res = await run_cleanup(s, None, now=NOW)
        await s.commit()
        left = sorted(e for (e,) in (await s.execute(select(Listing.external_id))).all())
        assert left == ["fresh"]
        assert res["users_deleted"] == 1
        assert [t for (t,) in (await s.execute(select(User.telegram_id))).all()] == [502]
        regs = sorted(e for (e,) in (await s.execute(select(ListingRegistry.external_id))).all())
        assert "ancient" not in regs and "old" in regs  # реестр живёт дольше контента
        assert [a for (a,) in (await s.execute(select(AdminAuditLog.action))).all()] == ["y"]
        hashes = (await s.execute(select(DeletionJournal.telegram_id_hash))).scalars().all()
        assert "h" not in hashes and len(hashes) == 1  # осталась запись об удалении пользователя 501
        _ = u, u2


async def test_subscription_expiry(sm):
    async with sm() as s:
        u = await _user(s, 601)
        sub = await accounts.grant_premium(s, u, 1)
        await s.flush()
        sub.ends_at = NOW - timedelta(minutes=1)
        await s.commit()
        await run_cleanup(s, None)
        await s.commit()
        await s.refresh(u)
        assert u.role == "FREE"
