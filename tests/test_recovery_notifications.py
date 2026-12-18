"""Рассылка о снятии последней задержки на маршруте."""

from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

from fastapi.testclient import TestClient

import core
import db
import incidents
import notifier
from contract import ParsedEvent
from main import app
from subscription_days import get_subscribers_today


def test_recovery_reaches_subscribers_only_after_last_incident_is_closed(monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_KEY", "123456:offline")
    monkeypatch.setenv("VK_TOKEN", "offline")
    monkeypatch.setattr(db, "_now", lambda: "2026-12-18T18:15:00")

    def recipients(route, kind, **kwargs):
        return get_subscribers_today(route, kind, now=datetime(2026, 12, 18, 18, 15), **kwargs)

    monkeypatch.setattr(incidents, "get_subscribers_today", recipients)
    monkeypatch.setattr(notifier, "get_subscribers_today", recipients)
    monkeypatch.setattr(notifier, "PACERS", {p: notifier.SendPacer(0) for p in ("telegram", "vk")})
    telegram = SimpleNamespace(send_message=AsyncMock(), close=AsyncMock())
    vk = SimpleNamespace(send_message=AsyncMock(), close=AsyncMock())
    monkeypatch.setattr(notifier, "TelegramAdapter", lambda: telegram)
    monkeypatch.setattr(notifier, "VKAdapter", lambda: vk)
    db.add_subscription("11", "telegram", 5, "tram")
    db.add_subscription("12", "vk", 5, "tram", time_from="18:00", time_to="20:00")
    db.add_subscription("13", "vk", 5, "tram", time_from="19:00", time_to="20:00")
    db.add_subscription("99", "telegram", 5, "bus")

    start = datetime(2026, 12, 18, 17)
    first = db.confirm_incident(ParsedEvent(5, "tram", "Поломка", 1, "", start_time=start), "demo")
    second = db.confirm_incident(ParsedEvent(5, "tram", "ДТП", 1, "", start_time=start), "demo")
    with TestClient(app) as client:
        first_url = f"/admin/incidents/{first.id}/resolve"
        assert client.post(first_url).status_code == 200
        telegram.send_message.assert_not_awaited()
        vk.send_message.assert_not_awaited()
        second_url = f"/admin/incidents/{second.id}/resolve"
        assert client.post(second_url).status_code == 200
        assert client.post(second_url).status_code == 409

    message = "Движение трамвая №5 восстановлено."
    telegram.send_message.assert_awaited_once_with("11", message)
    vk.send_message.assert_awaited_once_with("12", message)


def test_failed_recovery_does_not_reopen_incident(monkeypatch):
    db.add_subscription("11", "telegram", 5, "tram")
    event = db.confirm_incident(ParsedEvent(5, "tram", "Поломка", 1, ""), "demo")
    monkeypatch.setattr(core, "notify_subscribers", lambda *args, **kwargs: 0)
    with TestClient(app) as client:
        response = client.post(f"/admin/incidents/{event.id}/resolve")
    assert "Не все уведомления о восстановлении доставлены" in response.text
    assert incidents.get(event.id).status == "resolved"
