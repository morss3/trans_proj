"""Доставка уведомлений подписчикам маршрута."""

import asyncio
import logging
import os
from contextlib import AsyncExitStack

from adapters.telegram_adapter import TelegramAdapter
from adapters.vk_adapter import VKAdapter
from contract import TransportType
from db import get_subscribers_for_route

logger = logging.getLogger(__name__)


async def notify_subscribers(route: int, transport: TransportType, message: str) -> int:
    subscribers = await asyncio.to_thread(get_subscribers_for_route, route, transport)
    platforms = {subscriber.platform for subscriber in subscribers}
    sent_count = 0

    async with AsyncExitStack() as sessions:
        senders = {}
        for platform, token_name, adapter in (
            ("telegram", "TELEGRAM_BOT_KEY", TelegramAdapter),
            ("vk", "VK_TOKEN", VKAdapter),
        ):
            if platform not in platforms:
                continue
            if not os.getenv(token_name):
                logger.warning("Для рассылки в %s не настроен токен", platform)
                continue
            try:
                sender = adapter()
            except Exception:
                logger.warning("Не удалось создать клиент рассылки для %s", platform)
                continue
            sessions.push_async_callback(sender.close)
            senders[platform] = sender

        for subscriber in subscribers:
            sender = senders.get(subscriber.platform)
            if sender is None:
                continue
            try:
                await sender.send_message(subscriber.user_id, message)
            except Exception as error:
                logger.warning("Ошибка доставки в %s (%s)", subscriber.platform, type(error).__name__)
            else:
                sent_count += 1
    return sent_count
