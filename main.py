"""Запускает Telegram и ВК независимо друг от друга."""

import asyncio
import logging
from collections.abc import Callable

from dotenv import load_dotenv

from adapters.messenger import MessengerAdapter
from adapters.telegram_adapter import TelegramAdapter
from adapters.vk_adapter import VKAdapter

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
    load_dotenv()
    results = await asyncio.gather(
        run_bot("Telegram", TelegramAdapter),
        run_bot("ВК", VKAdapter),
    )
    if not any(results):
        raise SystemExit(1)


if __name__ == "__main__":
    asyncio.run(main())
