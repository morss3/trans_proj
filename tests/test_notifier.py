import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, call

import pytest
from aiogram.exceptions import TelegramRetryAfter
from aiogram.methods import SendMessage

import db
import notifier
from adapters.messenger import DeliveryRateLimited
from adapters.telegram_adapter import TelegramAdapter
from main import run_bot


def test_queue_retries_limit_and_continues_after_failure(monkeypatch):
    for platform, user_id, transport in [
        ("telegram", "11", "tram"),
        ("vk", "21", "tram"),
        ("vk", "22", "tram"),
        ("telegram", "12", "bus"),
    ]:
        db.add_subscription(user_id, platform, 5, transport)
    monkeypatch.setenv("TELEGRAM_BOT_KEY", "123456:offline")
    monkeypatch.setenv("VK_TOKEN", "offline")
    monkeypatch.setattr(notifier, "PACERS", {p: notifier.SendPacer(0) for p in ("telegram", "vk")})
    telegram = SimpleNamespace(
        send_message=AsyncMock(side_effect=[DeliveryRateLimited(0), None]), close=AsyncMock()
    )

    async def send_vk(user_id, text):
        if user_id == "21":
            raise PermissionError("test recipient unavailable")

    vk = SimpleNamespace(send_message=AsyncMock(side_effect=send_vk), close=AsyncMock())
    monkeypatch.setattr(notifier, "TelegramAdapter", lambda: telegram)
    monkeypatch.setattr(notifier, "VKAdapter", lambda: vk)

    assert asyncio.run(notifier.notify_subscribers(5, "tram", "Задержка")) == 2
    assert telegram.send_message.await_args_list == [call("11", "Задержка"), call("11", "Задержка")]
    assert {item.args[0] for item in vk.send_message.await_args_list} == {"21", "22"}
    telegram.close.assert_awaited_once()
    vk.close.assert_awaited_once()


def test_notifier_sends_only_to_subscribers_active_today(monkeypatch):
    db.add_subscription("weekday", "telegram", 3, "tram", (1 << 1) | (1 << 3))
    db.add_subscription("everyday", "telegram", 3, "tram")
    monkeypatch.setattr(notifier, "weekday_for_notification", lambda: 0)
    monkeypatch.setenv("TELEGRAM_BOT_KEY", "123456:offline")
    sender = SimpleNamespace(send_message=AsyncMock(), close=AsyncMock())
    monkeypatch.setattr(notifier, "TelegramAdapter", lambda: sender)

    sent = asyncio.run(notifier.notify_subscribers(3, "tram", "Задержка"))

    assert sent == 1
    sender.send_message.assert_awaited_once_with("everyday", "Задержка")
    sender.close.assert_awaited_once()


def test_weekday_uses_configured_bot_timezone(monkeypatch):
    monkeypatch.setenv("BOT_TZ", "Pacific/Kiritimati")
    utc_time = datetime(2026, 12, 13, 12, 30, tzinfo=timezone.utc)

    class FrozenDateTime:
        @classmethod
        def now(cls, tz):
            return utc_time.astimezone(tz)

    monkeypatch.setattr(notifier, "datetime", FrozenDateTime)

    assert notifier.weekday_for_notification() == 0


def test_pacer_waits_for_server_and_caps_long_delays(monkeypatch):
    clock = 0.0
    pauses = []

    async def sleep(seconds):
        nonlocal clock
        pauses.append(seconds)
        clock += seconds

    monkeypatch.setattr(notifier, "monotonic", lambda: clock)
    monkeypatch.setattr(notifier.asyncio, "sleep", sleep)

    async def scenario():
        pacer = notifier.SendPacer(0.4)
        assert await pacer.acquire()
        pacer.defer(2.0)
        assert await pacer.acquire()
        assert pauses == [2.0]
        pacer.defer(notifier.MAX_RATE_WAIT + 1)
        assert not await pacer.acquire()

    asyncio.run(scenario())


def test_telegram_adapter_uses_retry_after(monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_KEY", "123456:offline")
    adapter = TelegramAdapter()
    adapter.bot.session = AsyncMock(side_effect=TelegramRetryAfter(
        method=SendMessage(chat_id=17, text="Тест"), message="test rate limit", retry_after=3
    ))
    with pytest.raises(DeliveryRateLimited) as caught:
        asyncio.run(adapter.send_message("17", "Тест"))
    assert caught.value.retry_after == 3


def test_bot_start_failure_does_not_stop_the_other_platform():
    failed = SimpleNamespace(start_polling=AsyncMock(side_effect=ConnectionError), close=AsyncMock())
    working = SimpleNamespace(start_polling=AsyncMock(), close=AsyncMock())

    async def scenario():
        return await asyncio.gather(
            run_bot("Telegram", lambda: failed), run_bot("ВК", lambda: working)
        )

    assert asyncio.run(scenario()) == [False, True]
    working.start_polling.assert_awaited_once()
    working.close.assert_awaited_once()
