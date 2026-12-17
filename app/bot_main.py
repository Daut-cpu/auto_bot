"""Процесс бота: aiogram (polling или webhook) + отправка уведомлений из очереди."""
from __future__ import annotations

import asyncio
import logging

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.fsm.storage.redis import RedisStorage
from aiogram.webhook.aiohttp_server import SimpleRequestHandler, setup_application
from aiohttp import web
from redis.asyncio import Redis

from app.bot.handlers import admin, fallback, filters, profile, start
from app.bot.middlewares import DbSessionMiddleware, RateLimitMiddleware, UserMiddleware
from app.config import get_settings
from app.db.session import init_engine
from app.privacy import setup_logging
from app.services.notifier import Notifier
from app.services.seed import seed_all

log = logging.getLogger("bot")


def build_dispatcher(sessionmaker, redis: Redis) -> Dispatcher:
    dp = Dispatcher(storage=RedisStorage(redis, state_ttl=86400, data_ttl=86400))
    for observer in (dp.message, dp.callback_query):
        observer.outer_middleware(DbSessionMiddleware(sessionmaker))
        observer.outer_middleware(RateLimitMiddleware(redis))
        observer.outer_middleware(UserMiddleware())
    dp.include_routers(start.router, admin.router, profile.router, filters.router, fallback.router)
    return dp


async def main() -> None:
    setup_logging("bot")
    s = get_settings()
    if not s.bot_token.get_secret_value():
        raise SystemExit("BOT_TOKEN is not set")
    sessionmaker = init_engine()
    async with sessionmaker() as session:
        await seed_all(session)
    redis = Redis.from_url(s.redis_url)
    bot = Bot(s.bot_token.get_secret_value(), default=DefaultBotProperties(parse_mode="HTML"))
    notifier = Notifier(bot, sessionmaker)
    dp = build_dispatcher(sessionmaker, redis)
    dp["notifier"] = notifier
    dp["sessionmaker"] = sessionmaker
    dp["redis"] = redis

    queue_task = asyncio.create_task(notifier.run_forever())
    try:
        if s.webhook_base_url:
            secret = s.webhook_secret.get_secret_value()
            if not secret:
                raise SystemExit("WEBHOOK_SECRET is required in webhook mode")
            await bot.set_webhook(
                s.webhook_base_url.rstrip("/") + s.webhook_path, secret_token=secret,
                allowed_updates=["message", "callback_query"], drop_pending_updates=False,
            )
            app = web.Application()
            # SimpleRequestHandler проверяет заголовок X-Telegram-Bot-Api-Secret-Token
            SimpleRequestHandler(dispatcher=dp, bot=bot, secret_token=secret).register(app, path=s.webhook_path)
            setup_application(app, dp, bot=bot)
            runner = web.AppRunner(app)
            await runner.setup()
            await web.TCPSite(runner, s.webhook_host, s.webhook_port).start()
            log.info("webhook mode started")
            await asyncio.Event().wait()
        else:
            await bot.delete_webhook(drop_pending_updates=False)
            log.info("polling mode started")
            await dp.start_polling(bot, allowed_updates=["message", "callback_query"])
    finally:
        queue_task.cancel()
        await bot.session.close()
        await redis.aclose()


if __name__ == "__main__":
    asyncio.run(main())
