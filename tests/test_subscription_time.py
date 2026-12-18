"""Проверки окон поездок и отправки без сетевых вызовов."""

import asyncio
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import core
import db
import graph
import notifier
from adapters import subscriptions
from contract import Incident
from subscription_days import describe_subscription, get_subscribers_today


def test_trip_time_saved_by_graph_and_displayed(monkeypatch):
    db.replace_schedule(5, "tram", [{"stop": "Вокзал", "time": "06:00"}])
    db.replace_schedule(10, "bus", [{"stop": "Автовокзал", "time": "06:10"}])
    result = graph.IntentClassification(intent="subscribe", confidence=0.9, trips=[
        graph.Trip(route=5, transport="tram", days=list(range(7))),
        graph.Trip(route=10, transport="bus", days=[4], time_from="19:30", time_to="20:30"),
    ])
    monkeypatch.setattr(graph, "create_opencode_model", lambda: SimpleNamespace(
        with_structured_output=lambda _: SimpleNamespace(invoke=lambda _: result),
    ))
    reply = core.ask("u1", "vk", "Каждый день езжу на пятом трамвае, по пятницам в 8 вечера на автобусе 10")
    tram, bus = db.list_subscriptions("u1", "vk")
    assert tram.days_mask == 127 and (tram.time_from, tram.time_to) == (None, None)
    assert bus.days_mask == 16 and (bus.time_from, bus.time_to) == ("19:30", "20:30")
    assert "19:30–20:30" in reply.text and "пт в 19:30–20:30" in describe_subscription(bus)
    assert "19:30–20:30" in subscriptions.subscription_reply("/my_subscriptions", "u1", "vk")


@pytest.mark.parametrize("status,finish_hour,expected", [
    ("active", None, {"morning", "evening", "legacy"}),
    ("resolved", 9, {"morning", "legacy"}),
    ("resolved", 20, {"morning", "evening", "legacy"}),
])
def test_active_and_resolved_incident_intervals(status, finish_hour, expected):
    db.add_subscription("morning", "telegram", 5, "tram", time_from="07:00", time_to="10:00")
    db.add_subscription("evening", "vk", 5, "tram", time_from="19:30", time_to="20:30")
    db.add_subscription("legacy", "telegram", 5, "tram")
    db.add_subscription("tomorrow", "vk", 5, "tram", days_mask=0, dates=["2026-12-19"],
                        time_from="19:30", time_to="20:30")
    incident = Incident(
        route=5, transport="tram", status=status, start_time=datetime(2026, 12, 18, 8),
        resolved_at=datetime(2026, 12, 18, finish_hour) if finish_hour else None,
        expected_end_time=datetime(2026, 12, 18, 8, 30),
    )
    actual = get_subscribers_today(5, "tram", incident=incident, now=datetime(2026, 12, 18, 20, 15))
    assert {item.user_id for item in actual} == expected


def test_overnight_window_uses_day_when_trip_begins():
    db.add_subscription("night", "vk", 5, "tram", days_mask=16,
                        time_from="23:30", time_to="00:30")
    incident = Incident(route=5, transport="tram", start_time=datetime(2026, 12, 19, 0, 5))
    now = datetime(2026, 12, 19, 0, 20)
    assert [item.user_id for item in get_subscribers_today(5, "tram", incident=incident, now=now)] == ["night"]
    assert not get_subscribers_today(5, "tram", incident=incident, now=now.replace(hour=1))


@pytest.mark.parametrize("incident,now_hour,expected", [
    (Incident(start_time=datetime(2026, 12, 18, 20)), 21, {"12", "13"}),
    (Incident(start_time=datetime(2026, 12, 18, 8),
              expected_end_time=datetime(2026, 12, 18, 21)), 11, {"11", "12", "13"}),
    (Incident(status="resolved", start_time=datetime(2026, 12, 18, 8),
              expected_end_time=datetime(2026, 12, 18, 21),
              resolved_at=datetime(2026, 12, 18, 9)), 20, {"11", "13"}),
], ids=["late-start", "active-before-evening", "resolved-before-evening"])
def test_notifier_sends_only_matching_trip_window(monkeypatch, incident, now_hour, expected):
    db.add_subscription("11", "telegram", 5, "tram", time_from="07:00", time_to="10:00")
    db.add_subscription("12", "telegram", 5, "tram", time_from="19:30", time_to="20:30")
    db.add_subscription("13", "telegram", 5, "tram")
    sender = SimpleNamespace(send_message=AsyncMock(), close=AsyncMock())
    monkeypatch.setenv("TELEGRAM_BOT_KEY", "123456:offline")
    monkeypatch.setattr(notifier, "TelegramAdapter", lambda: sender)
    monkeypatch.setattr(notifier, "PACERS", {"telegram": notifier.SendPacer(0)})
    monkeypatch.setattr(notifier, "get_subscribers_today", lambda route, transport, **kwargs:
        get_subscribers_today(route, transport, now=datetime(2026, 12, 18, now_hour), **kwargs))
    assert asyncio.run(notifier.notify_subscribers(5, "tram", "Задержка", incident=incident)) == len(expected)
    assert {call.args[0] for call in sender.send_message.await_args_list} == expected


def test_existing_subscription_rows_keep_no_window_after_migration(tmp_path, monkeypatch):
    import sqlite3

    path = tmp_path / "legacy-days.db"
    with sqlite3.connect(path) as connection:
        connection.executescript("""
            CREATE TABLE subscriptions(id INTEGER PRIMARY KEY, user_id TEXT, platform TEXT,
                route INTEGER, transport TEXT, days_mask INTEGER DEFAULT 127, dates TEXT DEFAULT '',
                UNIQUE(user_id, platform, route, transport));
            INSERT INTO subscriptions(user_id, platform, route, transport) VALUES ('old', 'vk', 5, 'tram');
        """)
    monkeypatch.setenv("DB_PATH", str(path))
    db.init_db()
    db.init_db()
    item, = db.list_subscriptions("old", "vk")
    assert item.time_from is None and item.time_to is None
    with pytest.raises(ValueError):
        db.add_subscription("old", "vk", 5, "tram", time_from="25:30", time_to="20:30")
