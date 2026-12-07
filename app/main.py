import asyncio
import os

import uvicorn
from aiogram import Bot, Dispatcher
from dotenv import load_dotenv

# Load local environment before importing modules that read settings.
load_dotenv()

from database.db import initialize_db, DATABASE_PATH
from bot.handlers import router
from app.api import app as api_app


async def main():
    load_dotenv()

    bot_token = os.getenv("BOT_TOKEN")

    if not bot_token:
        raise RuntimeError(
            "BOT_TOKEN is missing from your .env file."
        )

    # Initialize database
    await initialize_db()
    print(f"DustFlow database: {DATABASE_PATH}")

    # Create Telegram bot
    bot = Bot(token=bot_token)

    # Create dispatcher
    dispatcher = Dispatcher()
    dispatcher.include_router(router)

    # Configure API server
    api_host = os.getenv("API_HOST", "0.0.0.0")
    api_port = int(os.getenv("PORT", os.getenv("API_PORT", "8000")))

    api_config = uvicorn.Config(
        api_app,
        host=api_host,
        port=api_port,
        log_level=os.getenv("LOG_LEVEL", "info"),
    )

    api_server = uvicorn.Server(api_config)

    # A leftover webhook makes long polling fail with 409 Conflict and the
    # bot looks dead. Clear it on boot so both modes can coexist.
    try:
        await bot.delete_webhook(drop_pending_updates=False)
    except Exception as exc:  # noqa: BLE001
        print(f"Could not clear webhook before polling: {exc}")

    me = await bot.get_me()
    print(f"DustFlow bot is starting as @{me.username}...")

    # Referral invite links are built from BOT_USERNAME. If it is not set in
    # the environment, use the username the bot actually runs as so links are
    # never null in production.
    try:
        from app import api as api_module

        if not api_module.BOT_USERNAME and me.username:
            api_module.BOT_USERNAME = me.username
            print(f"Referral invite links will use @{me.username}")
    except Exception as exc:  # noqa: BLE001
        print(f"Could not set BOT_USERNAME for invite links: {exc}")

    print(
        "DustFlow API is starting on "
        f"http://{api_host}:{api_port}"
    )

    try:
        await asyncio.gather(
            dispatcher.start_polling(bot),
            api_server.serve()
        )

    finally:
        api_server.should_exit = True
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())