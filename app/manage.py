"""Служебные команды: python -m app.manage <команда>."""
from __future__ import annotations

import argparse
import asyncio

from sqlalchemy import update

from app.db.models import Source
from app.db.session import init_engine
from app.privacy import setup_logging
from app.services import accounts, cleanup
from app.services.seed import seed_all


async def _main(cmd: str) -> None:
    sm = init_engine()
    async with sm() as s:
        if cmd == "seed":
            await seed_all(s)
        elif cmd == "apply-deletion-journal":
            n = await accounts.apply_deletion_journal(s)
            print(f"deleted accounts from journal: {n}")
        elif cmd == "warmup-all":
            # после восстановления из копии: объявления/реестр собираются заново без рассылки
            await s.execute(update(Source).values(warmup_mode=True))
            print("warmup mode enabled for all sources")
        elif cmd == "cleanup":
            print(await cleanup.run_cleanup(s))
        await s.commit()


def main() -> None:
    setup_logging("manage")
    p = argparse.ArgumentParser()
    p.add_argument("command", choices=["seed", "apply-deletion-journal", "warmup-all", "cleanup"])
    asyncio.run(_main(p.parse_args().command))


if __name__ == "__main__":
    main()
