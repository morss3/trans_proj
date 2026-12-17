from concurrent.futures import ThreadPoolExecutor
import sqlite3

import pytest

import db
from contract import ParsedEvent
from db import (add_subscription, close_ticket, confirm_incident, create_ticket,
                get_active_incidents, get_all_active_incidents, get_dialogs, get_schedule,
                get_subscribers_for_route, list_open_tickets, list_subscriptions,
                log_dialog, normalize_transport, remove_subscription, replace_schedule,
                resolve_incident, set_rating)


def event(route=5, transport="tram", reason="ДТП на Ленина"):
    return ParsedEvent(route=route, transport=transport, reason=reason,
                       confidence=0.9, raw_text="test")


# --- транспорт
def test_normalize_transport():
    assert normalize_transport("Трамвай") == "tram"
    assert normalize_transport("автобусы") == "bus"
    assert normalize_transport("") == "bus"
    assert normalize_transport("tram") == "tram"


# --- инциденты
def test_confirm_and_get_active():
    inc = confirm_incident(event(), "d1")
    assert inc.id is not None and inc.status == "active"
    found = get_active_incidents(5, "tram")
    assert [i.id for i in found] == [inc.id]
    assert found[0].reason == "ДТП на Ленина"
    assert found[0].expected_end_time is not None


def test_get_active_accepts_russian_transport():
    confirm_incident(event(), "d1")
    assert len(get_active_incidents(5, "трамвай")) == 1


def test_no_incidents_returns_empty_list():
    assert get_active_incidents(99, "bus") == []
    assert get_all_active_incidents() == []


def test_other_route_not_returned():
    confirm_incident(event(route=5), "d1")
    assert get_active_incidents(10, "tram") == []
    assert get_active_incidents(5, "bus") == []


def test_duplicate_incident_not_created():
    a = confirm_incident(event(), "d1")
    b = confirm_incident(event(), "d2")
    assert a.id == b.id
    assert len(get_all_active_incidents()) == 1


def test_concurrent_confirmations_create_one_incident():
    with ThreadPoolExecutor(max_workers=4) as executor:
        confirmed = list(executor.map(lambda _: confirm_incident(event(), "d1"), range(8)))

    assert len({incident.id for incident in confirmed}) == 1
    assert len(get_all_active_incidents()) == 1


def test_resolve_incident():
    inc = confirm_incident(event(), "d1")
    done = resolve_incident(inc.id, "d1")
    assert done.status == "resolved"
    assert get_active_incidents(5, "tram") == []


def test_resolve_unknown_incident_raises():
    with pytest.raises(ValueError):
        resolve_incident(12345, "d1")


def test_bad_transport_rejected():
    with pytest.raises(ValueError):
        confirm_incident(event(transport="ракета"), "d1")


# --- подписки
def test_subscriptions_flow():
    assert add_subscription("u1", "telegram", 5, "tram") is True
    assert add_subscription("u1", "telegram", 5, "tram") is False  # дубль
    assert add_subscription("u1", "telegram", 10, "bus") is True
    subs = list_subscriptions("u1", "telegram")
    assert [s.route for s in subs] == [5, 10]
    assert [s.days_mask for s in subs] == [127, 127]
    assert remove_subscription("u1", "telegram", 5) is True
    assert remove_subscription("u1", "telegram", 5) is False
    assert [s.route for s in list_subscriptions("u1", "telegram")] == [10]


def test_subscription_days_filter_and_update():
    tuesday_and_thursday = (1 << 1) | (1 << 3)
    add_subscription("u1", "telegram", 3, "tram", tuesday_and_thursday)
    add_subscription("u2", "telegram", 3, "tram")

    assert {sub.user_id for sub in get_subscribers_for_route(3, "tram", weekday=0)} == {"u2"}
    assert {sub.user_id for sub in get_subscribers_for_route(3, "tram", weekday=1)} == {"u1", "u2"}
    assert list_subscriptions("u1", "telegram")[0].days_mask == tuesday_and_thursday

    db.set_subscription_days("u1", "telegram", 3, "tram", 1 << 4)
    assert list_subscriptions("u1", "telegram")[0].days_mask == 1 << 4


def test_existing_subscription_schema_migrates_repeatedly(tmp_path, monkeypatch):
    legacy_path = tmp_path / "legacy.db"
    with sqlite3.connect(legacy_path) as connection:
        connection.execute(
            "CREATE TABLE subscriptions ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT NOT NULL, "
            "platform TEXT NOT NULL, route INTEGER NOT NULL, transport TEXT NOT NULL, "
            "UNIQUE (user_id, platform, route, transport))"
        )
        connection.execute(
            "INSERT INTO subscriptions (user_id, platform, route, transport) "
            "VALUES (?, ?, ?, ?)",
            ("legacy", "telegram", 3, "tram"),
        )
    monkeypatch.setenv("DB_PATH", str(legacy_path))

    db.init_db()
    db.init_db()

    assert list_subscriptions("legacy", "telegram")[0].days_mask == 127


def test_subscriptions_separated_by_platform():
    add_subscription("42", "telegram", 5, "tram")
    assert list_subscriptions("42", "vk") == []


def test_get_subscribers_for_route():
    add_subscription("u1", "telegram", 5, "tram")
    add_subscription("u2", "vk", 5, "tram")
    add_subscription("u3", "telegram", 5, "bus")
    subs = get_subscribers_for_route(5, "tram")
    assert {(s.user_id, s.platform) for s in subs} == {("u1", "telegram"), ("u2", "vk")}


def test_sql_looking_inputs_are_treated_as_values():
    confirm_incident(event(route=5, transport="tram", reason="Трамвай 5"), "d1")
    confirm_incident(event(route=99, transport="bus", reason="Автобус 99"), "d1")
    add_subscription("u1", "telegram", 5, "tram")
    replace_schedule(5, "tram", [{"stop": "Площадь", "time": "06:00"}])

    assert get_active_incidents(99, "bus' OR 1=1 --") == []
    assert get_schedule(5, "tram' OR 1=1 --") == []
    assert remove_subscription("u1' OR 1=1 --", "telegram", 5) is False
    assert remove_subscription("u1", "telegram", "5 OR 1=1 --") is False
    assert list_subscriptions("u1", "telegram")[0].route == 5
    assert get_active_incidents(5, "tram")[0].reason == "Трамвай 5"
    assert get_schedule(5, "tram")[0]["stop"] == "Площадь"


# --- расписание, тикеты, диалоги
def test_schedule_roundtrip():
    replace_schedule(5, "tram", [{"stop": "A", "time": "06:00"}, {"stop": "B", "time": "06:10"}])
    assert get_schedule(5, "tram") == [{"stop": "A", "time": "06:00"},
                                       {"stop": "B", "time": "06:10"}]
    replace_schedule(5, "tram", [{"stop": "C", "time": "07:00"}])
    assert get_schedule(5, "tram") == [{"stop": "C", "time": "07:00"}]
    assert get_schedule(99, "bus") == []


def test_stop_search_matches_inflected_destination():
    replace_schedule(7, "bus", [{"stop": "Стадион", "time": "06:20"}])

    matches = db.list_routes_serving_stop("стадиона")

    assert [(match["route"], match["transport"], match["stop"]) for match in matches] == [
        (7, "bus", "Стадион")
    ]


def test_tickets():
    tid = create_ticket("u1", "telegram", "бот врёт")
    assert tid >= 1
    assert [t["id"] for t in list_open_tickets()] == [tid]
    assert close_ticket(tid) is True
    assert list_open_tickets() == []


def test_dialog_log_and_rating():
    did = log_dialog("u1", "telegram", "вопрос", "ответ")
    assert set_rating(did, 4) is True
    d = get_dialogs(10)[0]
    assert d["rating"] == 4 and d["escalated"] == 0
    with pytest.raises(ValueError):
        set_rating(did, 7)
