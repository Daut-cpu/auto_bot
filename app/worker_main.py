"""Фоновый процесс: парсеры по расписанию, сопоставление с фильтрами, курсы, очистка, оповещения админа."""
from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timedelta, timezone

from aiogram import Bot
from redis.asyncio import Redis
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import get_settings
from app.db.models import ParserRun, Source
from app.db.session import init_engine
from app.parsers.http import PoliteHttpClient, RobotsDisallowedError, SourceBlockedError
from app.parsers.registry import get_parser_class
from app.privacy import setup_logging
from app.services import cleanup, currency, dispatch
from app.services import settings as st
from app.services.ingest import run_parser
from app.services.seed import seed_all

log = logging.getLogger("worker")


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class AdminAlerts:
    """Уведомления администратору о критических сбоях — без ПД и секретов, не чаще раза в час на тему."""

    def __init__(self, bot: Bot | None, redis: Redis | None):
        self.bot, self.redis = bot, redis

    async def send(self, key: str, text: str) -> None:
        admin_id = get_settings().admin_telegram_id
        if not self.bot or not admin_id:
            return
        if self.redis is not None and not await self.redis.set(f"alert:{key}", "1", nx=True, ex=3600):
            return
        try:
            await self.bot.send_message(admin_id, f"⚠️ {text}"[:4000], parse_mode=None)
        except Exception as e:
            log.warning("admin alert failed: %s", type(e).__name__)


async def run_source(
    sm: async_sessionmaker[AsyncSession], source_id: int, alerts: AdminAlerts,
    clients: dict[int, PoliteHttpClient] | None = None,
) -> None:
    async with sm() as s:
        src = await s.get(Source, source_id)
        if src is None:
            return
        src.running_since = utcnow()
        src.last_run_at = utcnow()
        src.run_requested_at = None
        code, cfg = src.code, dict(src.config or {})
        run = ParserRun(source_id=source_id, started_at=utcnow())
        s.add(run)
        await s.commit()
        run_id = run.id

    parser_cls = get_parser_class(code)
    defaults = dict(getattr(parser_cls, "default_config", {}) or {})
    http = PoliteHttpClient(
        get_settings().http_user_agent, delay_sec=float({**defaults, **cfg}.get("request_delay_sec", 1.5))
    )
    if clients is not None:
        clients[source_id] = http  # по нему планировщик видит, идёт ли обход
    error: str | None = None
    blocked = False
    try:
        if parser_cls is None:
            raise RuntimeError(f"parser module not found: {code}")
        async with sm() as s:
            src = await s.get(Source, source_id)
            parser = parser_cls(http, cfg)
            result, stats = await run_parser(s, src, parser)
            deferred = sum(1 for r in result.listings if r.hints.get("details_deferred") == "1")
            done = result.warmup_done if result.warmup_done is not None else (
                result.complete and deferred == 0 and not result.errors
            )
            if src.warmup_mode and done and stats.found > 0:  # пустой проход не завершает прогрев
                src.warmup_mode = False  # первичная загрузка завершена
            src.last_success_at = utcnow()
            src.last_found = stats.found
            src.consecutive_failures = 0
            if result.errors:
                src.last_error = "; ".join(sorted(set(result.errors)))[:500]
                src.last_error_at = utcnow()
            else:
                src.last_error = None  # старая ошибка не должна висеть после успешного прохода
            run = await s.get(ParserRun, run_id)
            run.ok, run.found, run.new, run.updated, run.removed = True, stats.found, stats.new, stats.updated, stats.removed
            run.unrecognized_locations = stats.unrecognized_locations
            run.error = src.last_error if result.errors else None
            run.finished_at = utcnow()
            src.running_since = None
            await s.commit()
            log.info("source %s: found=%d new=%d updated=%d removed=%d complete=%s",
                     code, stats.found, stats.new, stats.updated, stats.removed, result.complete)
            if stats.flood_guard:
                await alerts.send(
                    f"flood:{code}",
                    f"Источник {src.name}: за проход слишком много «новых» объявлений ({stats.new}). "
                    "Рассылка по ним остановлена предохранителем, объявления доступны в поиске. "
                    "Порог — «max_new_notify_per_pass» в настройках.",
                )
    except (SourceBlockedError, RobotsDisallowedError) as e:
        blocked = True
        error = f"{type(e).__name__}: {str(e)[:200]}"
    except Exception as e:
        error = f"{type(e).__name__}: {str(e)[:200]}"
        log.exception("source %s failed", code)
    finally:
        await http.aclose()
        if clients is not None and clients.get(source_id) is http:
            del clients[source_id]

    if error is not None:
        async with sm() as s:
            src = await s.get(Source, source_id)
            src.last_error, src.last_error_at = error, utcnow()
            src.consecutive_failures = (src.consecutive_failures or 0) + 1
            src.running_since = None
            run = await s.get(ParserRun, run_id)
            if run is not None:
                run.ok, run.error, run.finished_at = False, error, utcnow()
            failures = src.consecutive_failures
            name = src.name
            await s.commit()
        if blocked:
            await alerts.send(f"blocked:{code}", f"Источник {name}: доступ ограничен ({error}). Обход защиты не выполняется — требуется согласование с владельцем сайта.")
        elif failures >= 3:
            await alerts.send(f"fail:{code}", f"Источник {name}: {failures} ошибок подряд. Последняя: {error}")


class Worker:
    def __init__(self, sm: async_sessionmaker[AsyncSession], redis: Redis | None, alerts: AdminAlerts):
        self.sm, self.redis, self.alerts = sm, redis, alerts
        self.running: dict[int, asyncio.Task] = {}
        self.clients: dict[int, PoliteHttpClient] = {}
        self.last_cleanup = datetime.min.replace(tzinfo=timezone.utc)
        self.last_rates = datetime.min.replace(tzinfo=timezone.utc)
        self.last_recalc = datetime.min.replace(tzinfo=timezone.utc)

    async def schedule_sources(self) -> None:
        async with self.sm() as s:
            stuck_min = int(await st.get(s, "stuck_run_minutes"))
            sources = (await s.execute(select(Source).order_by(Source.id))).scalars().all()
            now = utcnow()
            for src in sources:
                if src.id in self.running and not self.running[src.id].done():
                    if self._is_stuck(src, now, stuck_min):
                        self.running[src.id].cancel()
                        await self.alerts.send(
                            f"stuck:{src.code}",
                            f"Источник {src.name}: более {stuck_min} мин нет обращений к сайту — проход прерван. "
                            "Уже найденные объявления сохранены.",
                        )
                    continue
                if src.running_since is not None:
                    # остался флаг от прошлого запуска процесса
                    await s.execute(update(Source).where(Source.id == src.id).values(running_since=None))
                due = src.enabled and (src.last_run_at is None or now - src.last_run_at >= timedelta(minutes=src.interval_minutes))
                if due or src.run_requested_at is not None:
                    # ручной запуск возможен и для выключенного источника
                    self.running[src.id] = asyncio.create_task(run_source(self.sm, src.id, self.alerts, self.clients))
            await s.commit()

    def _is_stuck(self, src: Source, now: datetime, stuck_min: int) -> bool:
        """Завис = нет запросов к сайту дольше stuck_min (долгий, но живой полный проход не прерывается).

        Страховка: проход дольше 12 ч прерывается в любом случае.
        """
        if src.running_since and now - src.running_since > timedelta(hours=12):
            return True
        http = self.clients.get(src.id)
        if http is None:
            return bool(src.running_since and now - src.running_since > timedelta(minutes=stuck_min))
        return time.monotonic() - http.last_activity > stuck_min * 60

    async def match(self, batch: int = 500) -> None:
        async with self.sm() as s:
            while True:
                processed, _created = await dispatch.match_pending(s, batch)
                await s.commit()
                if processed < batch:
                    break

    async def periodic(self) -> None:
        now = utcnow()
        async with self.sm() as s:
            cfg = await st.load_all(s, force=True)
        if now - self.last_rates >= timedelta(hours=int(cfg["currency_refresh_hours"])):
            self.last_rates = now
            try:
                async with self.sm() as s:
                    await currency.fetch_rates(s)
                    await currency.recalc_foreign_prices(s)
                    await s.commit()
                self.last_recalc = now
            except Exception as e:
                log.warning("currency refresh failed: %s", type(e).__name__)
                self.last_rates = now - timedelta(hours=int(cfg["currency_refresh_hours"])) + timedelta(minutes=30)
                await self.alerts.send("currency", f"Не удалось получить курс валют ({type(e).__name__}). Используется последний сохранённый курс (не старше 3 суток).")
        if now - self.last_cleanup >= timedelta(minutes=int(cfg["cleanup_interval_minutes"])):
            self.last_cleanup = now
            try:
                async with self.sm() as s:
                    await cleanup.run_cleanup(s, self.redis)
                    await s.commit()
            except Exception:
                log.exception("cleanup failed")
                await self.alerts.send("cleanup", "Ошибка автоматической очистки данных.")

    async def run_forever(self) -> None:
        while True:
            for step in (self.schedule_sources, self.match, self.periodic):
                try:
                    await step()
                except asyncio.CancelledError:
                    raise
                except Exception:
                    log.exception("worker step %s failed", step.__name__)
            await asyncio.sleep(5)


async def main() -> None:
    setup_logging("worker")
    s = get_settings()
    sm = init_engine()
    async with sm() as session:
        await seed_all(session)
    redis = Redis.from_url(s.redis_url)
    token = s.bot_token.get_secret_value()
    bot = Bot(token) if token else None
    worker = Worker(sm, redis, AdminAlerts(bot, redis))
    try:
        await worker.run_forever()
    finally:
        if bot:
            await bot.session.close()
        await redis.aclose()


if __name__ == "__main__":
    asyncio.run(main())
