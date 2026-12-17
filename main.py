"""Запускает Telegram и ВК независимо друг от друга."""

import asyncio
import logging
from collections.abc import Callable

from dotenv import load_dotenv

from adapters.messenger import MessengerAdapter

import sqlite3
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from fastapi.responses import RedirectResponse

from admin.routes import BASE, router, database_error

app = FastAPI(title="Транспортная система")
app.mount("/admin/static", StaticFiles(directory=BASE / "static"), name="admin_static")
app.include_router(router)
app.add_exception_handler(sqlite3.Error, database_error)


@app.get("/")
def home():
    return RedirectResponse("/admin/")


@app.get("/health")
def health():
    return {"status": "ok"}


logger = logging.getLogger(__name__)


async def run_bot(platform: str, factory: Callable[[], MessengerAdapter]) -> bool:
    adapter = None
    try:
        adapter = factory()
        await adapter.start_polling()
        return True
    except Exception as error:
        logger.error("Бот %s остановился (%s)", platform, type(error).__name__)
        return False
    finally:
        if adapter is not None:
            try:
                await adapter.close()
            except Exception as error:
                logger.warning("Не удалось закрыть клиент %s (%s)", platform, type(error).__name__)


async def main() -> None:
    from adapters.telegram_adapter import TelegramAdapter
    from adapters.vk_adapter import VKAdapter
    load_dotenv()
    results = await asyncio.gather(
        run_bot("Telegram", TelegramAdapter),
        run_bot("ВК", VKAdapter),
    )
    if not any(results):
        raise SystemExit(1)


if __name__ == "__main__":
    import argparse
    import uvicorn

    parser = argparse.ArgumentParser()
    parser.add_argument("--with-telegram", action="store_true",
                        help="Запустить панель и Telegram в одном процессе")
    args = parser.parse_args()

    async def combined():
        from adapters.telegram_adapter import TelegramAdapter
        server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=8000))
        bot = asyncio.create_task(run_bot("Telegram", TelegramAdapter))
        try:
            await server.serve()
        finally:
            bot.cancel()
            await asyncio.gather(bot, return_exceptions=True)

    asyncio.run(combined() if args.with_telegram else main())
