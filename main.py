from __future__ import annotations

import asyncio
import logging
import sys

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode

from app.ai_agent import RedditAIAgent
from app.bot import build_router, run_background_scanner
from app.config import load_settings
from app.db import Database


def configure_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
    )


async def run() -> None:
    configure_logging()
    logger = logging.getLogger("main")
    settings = load_settings()

    if not settings.bot_token or "REPLACE_WITH_YOUR" in settings.bot_token:
        logger.error(
            "BOT_TOKEN is not configured! Copy .env.example to .env and set BOT_TOKEN from @BotFather."
        )
        sys.exit(1)

    db = Database(settings.db_path)
    await db.connect()
    await db.seed_subreddits_if_empty(settings.load_default_subreddits())

    agent = RedditAIAgent(db=db, settings=settings)
    bot = Bot(
        token=settings.bot_token,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    me = await bot.get_me()
    logger.info("Reddit Auto Bot authorized as @%s (id=%s)", me.username, me.id)

    dp = Dispatcher()
    dp.include_router(build_router(db=db, settings=settings, agent=agent))

    stop_event = asyncio.Event()
    scanner_task = asyncio.create_task(
        run_background_scanner(
            bot=bot,
            settings=settings,
            agent=agent,
            stop_event=stop_event,
        )
    )

    try:
        logger.info("Starting polling...")
        await dp.start_polling(bot)
    finally:
        stop_event.set()
        scanner_task.cancel()
        await asyncio.gather(scanner_task, return_exceptions=True)
        await agent.close()
        await bot.session.close()
        await db.close()
        logger.info("Shutdown complete.")


if __name__ == "__main__":
    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        pass
