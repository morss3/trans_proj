"""Доставка уведомлений из очередей Telegram и ВК."""

import asyncio
import logging
import os
from collections import defaultdict
from contextlib import AsyncExitStack
from datetime import datetime
from threading import Lock
from time import monotonic
from zoneinfo import ZoneInfo

from adapters.messenger import DeliveryRateLimited, MessengerAdapter
from adapters.telegram_adapter import TelegramAdapter
from adapters.vk_adapter import VKAdapter
from contract import Incident, Platform, TransportType
from incidents import get as get_incident
from subscription_days import get_subscribers_today

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 3
MAX_RATE_WAIT = 45.0
SEND_TIMEOUT = 15.0


class SendPacer:
    """Общий интервал отправки для платформы даже при параллельных рассылках."""

    def __init__(self, interval: float):
        self.interval = interval
        self._next_at = 0.0
        self._lock = Lock()

    def defer(self, seconds: float) -> None:
        with self._lock:
            self._next_at = max(self._next_at, monotonic() + seconds)

    async def acquire(self) -> bool:
        deadline = monotonic() + MAX_RATE_WAIT
        while True:
            with self._lock:
                now = monotonic()
                delay = self._next_at - now
                if delay <= 0:
                    self._next_at = now + self.interval
                    return True
                if self._next_at > deadline:
                    return False
            await asyncio.sleep(delay)


PACERS = {"telegram": SendPacer(0.1), "vk": SendPacer(0.4)}


def weekday_for_notification() -> int:
    """Возвращает текущий день недели в заданном часовом поясе бота."""
    timezone = ZoneInfo(os.getenv("BOT_TZ", "Europe/Moscow"))
    return datetime.now(timezone).weekday()


async def _deliver(
    sender: MessengerAdapter, platform: Platform, user_id: str, message: str
) -> bool:
    pacer = PACERS[platform]
    for _ in range(MAX_ATTEMPTS):
        if not await pacer.acquire():
            logger.warning("Пропущено уведомление: длительное ограничение отправки в %s", platform)
            return False
        try:
            await asyncio.wait_for(sender.send_message(user_id, message), timeout=SEND_TIMEOUT)
        except DeliveryRateLimited as error:
            pacer.defer(error.retry_after)
        except Exception as error:
            logger.warning("Ошибка доставки в %s (%s)", platform, type(error).__name__)
            return False
        else:
            return True

    logger.warning("Достигнут предел повторов отправки в %s", platform)
    return False


async def _send_queue(
    sender: MessengerAdapter, platform: Platform, messages: list[tuple[str, str]]
) -> set[tuple[Platform, str]]:
    sent = set()
    for user_id, message in messages:
        while len(message) > 3500:
            split = message.rfind("\n", 0, 3500)
            if split <= 0:
                split = 3500
            if not await _deliver(sender, platform, user_id, message[:split]):
                break
            message = message[split:].lstrip("\n")
        else:
            if await _deliver(sender, platform, user_id, message):
                sent.add((platform, user_id))
    return sent


async def notify_subscribers(
    route: int, transport: TransportType, message: str, *, incident: Incident | None = None,
) -> int:
    """Подбирает подписчиков на момент отправки и доставляет уведомления."""
    if incident is not None and incident.id is not None:
        incident = await asyncio.to_thread(get_incident, incident.id) or incident
    filters = {"incident": incident} if incident is not None else {}
    subscribers = await asyncio.to_thread(get_subscribers_today, route, transport, **filters)
    sent = await send_passenger_messages({
        (subscriber.platform, subscriber.user_id): message for subscriber in subscribers
    })
    return len(sent)


async def send_passenger_messages(messages: dict[tuple[Platform, str], str]) -> set[tuple[Platform, str]]:
    recipients = defaultdict(list)
    for (platform, user_id), message in messages.items():
        recipients[platform].append((user_id, message))
    async with AsyncExitStack() as sessions:
        deliveries = []
        for platform, token_name, adapter in (
            ("telegram", "TELEGRAM_BOT_KEY", TelegramAdapter),
            ("vk", "VK_TOKEN", VKAdapter),
        ):
            queue = recipients.get(platform)
            if not queue:
                continue
            if not os.getenv(token_name):
                logger.warning("Для рассылки в %s не настроен токен", platform)
                continue
            try:
                sender = adapter()
            except Exception:
                logger.warning("Не удалось создать клиент рассылки для %s", platform)
                continue
            sessions.push_async_callback(_close_sender, sender, platform)
            deliveries.append(_send_queue(sender, platform, queue))

        return set().union(*(await asyncio.gather(*deliveries)))


async def _close_sender(sender, platform):
    try:
        await sender.close()
    except Exception as error:
        logger.warning("Ошибка закрытия клиента %s (%s)", platform, type(error).__name__)
