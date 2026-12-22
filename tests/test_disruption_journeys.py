import asyncio
import json
from datetime import datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import db
import incidents
import journeys
import notifier
from admin import segment_hints
from contract import Incident
from journeys import reply_to_command, scheduled_paths, scheduled_segments, store_journey
from main import app

ORIGIN = "Дворец водных видов спорта"
ARENA = "Татнефть Арена"
DESTINATION = "Улица Четаева"


def test_proposals_prefill_explicit_segment_and_offer_choices_for_landmark():
    db.replace_schedule(74, "bus", [
        {"stop": ORIGIN, "time": "14:00"}, {"stop": ARENA, "time": "14:05"},
        {"stop": "СК Олимп", "time": "14:09"},
    ], start_time="14:00")
    routes = [{"transport": "bus", "route": 74}]
    explicit = "Проезд перекрыт от Дворца водных видов спорта до Татнефть Арены."
    db.create_proposal("901", "telegram", explicit, "Чистопольская", "Перекрытие", routes)
    db.create_proposal("902", "telegram", "ДТП у Татнефть Арены.", "Чистопольская", "ДТП", routes)
    with TestClient(app) as client:
        page = client.get("/admin/proposals").text
    assert f'name="block_from" maxlength="160" value="{ORIGIN}"' in page
    assert f'name="block_to" maxlength="160" value="{ARENA}"' in page
    assert "Участок из сообщения найден в расписании." in page
    assert f'data-segment-from="{ORIGIN}" data-segment-to="{ARENA}"' in page
    assert f'data-segment-from="{ARENA}" data-segment-to="СК Олимп"' in page
    assert not db.get_all_active_incidents()
    segments = scheduled_segments()
    assert segment_hints.hints("Проезд перекрыт от Татнефть Арены до Дворца водных видов спорта.",
                              [("bus", 74)], segments)[0] is None
    assert segment_hints.hints("Автобус едет от Дворца водных видов спорта до Татнефть Арены.",
                              [("bus", 74)], segments)[0] is None
    assert segment_hints.hints("Проезд не перекрыт от Дворца водных видов спорта до Татнефть Арены.",
                              [("bus", 74)], segments)[0] is None


def test_dispatcher_combines_reports_and_warns_only_affected_journey(monkeypatch):
    schedules = Path(__file__).resolve().parents[1] / "data" / "schedules.json"
    db.import_schedules(json.loads(schedules.read_text(encoding="utf-8")))
    monkeypatch.delenv("DISPATCHER_ROUTES", raising=False)
    monkeypatch.setattr(db, "_now", lambda: "2026-12-21T13:49:00")
    chosen = [{"transport": "bus", "route": 74}]
    a = db.create_proposal("901", "telegram", "Автобусы стоят на Чистопольской", "Чистопольская",
                           "Задержка", chosen)
    b = db.create_proposal("902", "vk", "ДТП у Татнефть Арены", "Чистопольская", "ДТП", chosen)
    c = db.create_proposal("903", "telegram", "74 стоит на Чистопольской", "Чистопольская", "Задержка", chosen)
    same_author = db.create_proposal("902", "vk", "Повтор сообщения", "Чистопольская", "ДТП", chosen)
    assert same_author == b
    old = db.create_proposal("904", "telegram", "Другой сбой", "Улица Четаева", "Задержка", chosen)
    with db.get_conn() as connection:
        duplicate = connection.execute(
            "INSERT INTO incident_proposals "
            "(user_id, platform, raw_text, street, reason, affected_routes, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("902", "vk", "Ещё одно наблюдение", "Чистопольская", "ДТП",
             json.dumps(chosen), "2026-12-21T13:50:00"),
        ).lastrowid
    assert "сохранена" in reply_to_command("101", "telegram",
                                         f"/trip автобус 74 | {ORIGIN} | {DESTINATION} | 13:55")
    assert "сохранена" in reply_to_command("202", "vk",
                                         f"/trip автобус 74 | Улица Ф.Амирхана | {DESTINATION} | 14:15")
    db.add_subscription("202", "vk", 74, "bus")
    messages = []

    async def send(payload):
        messages.extend(payload.items())
        return set(payload)

    monkeypatch.setattr(notifier, "send_passenger_messages", send)
    monkeypatch.setattr(db, "_now", lambda: "2026-12-21T13:55:00")
    with TestClient(app) as client:
        proposals = client.get("/admin/proposals")
        assert "Похожие наблюдения" in proposals.text
        assert "Интервал между сообщениями" in proposals.text
        assert not db.get_all_active_incidents()
        url = f"/admin/proposals/{a}/approve"
        data = {"selected": "bus:74", "block_from": ORIGIN, "block_to": ARENA,
                "expected_end_time": "2026-12-21T14:40"}
        assert client.post(url, data=data | {"related": [b, old]}).status_code == 422
        assert client.post(url, data=data | {"related": [b, duplicate]}).status_code == 422
        assert client.post(url, data=data | {"block_from": ARENA, "block_to": ORIGIN}).status_code == 422
        assert len(db.list_proposals()) == 5
        approved = client.post(url, data=data | {"related": [b, c]}, follow_redirects=False)
        assert approved.status_code == 303
        assert {row["id"] for row in db.list_proposals("approved")} == {a, b, c}
        incident_url = approved.headers["location"]
        details = client.get(incident_url).text
        assert "Наблюдения пассажиров · 3" in details
        assert "6 мин 0 с" in details
        assert "Автобус №74, Автобус №75" in details
        assert "Поездок с объездом</dt><dd>1 из 1" in details
        assert "Затронуто пассажиров</dt><dd>1" in details
        assert "Уведомления о поездках доставлены</dt><dd>1 из 1" in details
        assert client.post(url, data=data).status_code == 422
        assert len(messages) == 2
        journey = dict(messages)[("telegram", "101")]
        assert f"Автобус №28: 14:10 {ORIGIN} → 14:24 {DESTINATION}" in journey
        assert "14 мин" in journey and "5 мин позже" in journey
        assert f"Затронут участок твоей поездки: {ORIGIN} → {ARENA}." in journey
        assert "Расчёт основан на загруженном расписании" in journey
        subscriber = dict(messages)[("vk", "202")]
        assert subscriber == "Автобус №74. Задержка Ожидаемое окончание: 21.12 14:40 МСК."
        assert client.post(incident_url + "/resolve", follow_redirects=False).status_code == 303
        assert client.post(incident_url + "/resolve", follow_redirects=False).status_code == 409
        assert len(messages) == 4
        recovery = dict(messages[2:])
        assert recovery[("telegram", "101")] == f"✅ Движение на участке {ORIGIN} → {ARENA} восстановлено."
        assert recovery[("vk", "202")] == "Движение автобуса №74 восстановлено."


def test_detour_checks_direction_transfer_and_other_closures(monkeypatch):
    def schedule(route, stops):
        db.replace_schedule(route, "bus", [{"stop": name, "time": at} for name, at in stops],
                            start_time=stops[0][1])

    schedule(1, [("А", "12:00"), ("Б", "12:05"), ("В", "12:10")])
    schedule(2, [("А", "12:02"), ("Г", "12:06")])
    schedule(3, [("Г", "12:11"), ("В", "12:20")])
    schedule(4, [("Г", "12:08"), ("В", "12:15")])  # двух минут на пересадку недостаточно
    schedule(5, [("Г", "12:12"), ("В", "12:16")])  # у маршрута уже есть сбой
    schedule(6, [("Б", "12:00"), ("А", "12:05")])  # обратное направление открыто
    monkeypatch.setattr(db, "_now", lambda: "2026-12-21T11:55:00")
    reply_to_command("101", "vk", "/trip автобус 1 | А | В | 11:55")
    reply_to_command("202", "telegram", "/trip автобус 6 | Б | А | 11:55")
    db.save_incident(Incident(route=5, transport="bus", reason="Задержка",
                              start_time=datetime(2026, 12, 21, 11, 55)), "dispatcher")
    item, _ = db.save_incident(Incident(route=1, transport="bus", reason="Перекрытие",
                                        block_from="А", block_to="Б",
                                        start_time=datetime(2026, 12, 21, 11, 55)), "dispatcher")
    from journeys import notifications

    messages = notifications(item)
    assert set(messages) == {("vk", "101")}
    assert "Автобус №2: 12:02 А → 12:06 Г" in messages["vk", "101"]
    assert "Автобус №3: 12:11 Г → 12:20 В" in messages["vk", "101"]
    assert "Автобус №4" not in messages["vk", "101"]
    assert "Автобус №5" not in messages["vk", "101"]


def test_segment_span_covers_intermediate_stops(monkeypatch):
    db.replace_schedule(74, "bus", [
        {"stop": "А", "time": "12:00"}, {"stop": "Б", "time": "12:05"},
        {"stop": "В", "time": "12:10"}, {"stop": "Г", "time": "12:15"},
    ], start_time="12:00")
    monkeypatch.setattr(db, "_now", lambda: "2026-12-21T11:55:00")
    reply_to_command("101", "vk", "/trip автобус 74 | А | Г | 11:55")
    text = "Перекрыто движение на участке от остановки «А» до остановки «В»."
    assert segment_hints.hints(
        text, [("bus", 74)], scheduled_segments(), scheduled_paths())[0] == ("А", "В")
    text = "Автобусы 74 не ходят от остановки «А» до остановки «В»."
    assert segment_hints.hints(
        text, [("bus", 74)], scheduled_segments(), scheduled_paths())[0] == ("А", "В")
    with db.get_conn() as connection:
        assert journeys.validate_segment(connection, "bus", 74, "А", "В") == ("А", "В")
        with pytest.raises(journeys.SegmentError):
            journeys.validate_segment(connection, "bus", 74, "В", "А")
    item, _ = db.save_incident(Incident(route=74, transport="bus", reason="Работы",
                                        block_from="А", block_to="В",
                                        start_time=datetime(2026, 12, 21, 11, 55)), "dispatcher")
    from journeys import notifications

    messages = notifications(item)
    assert set(messages) == {("vk", "101")}
    assert "Перекрыт участок А → В" in messages["vk", "101"]


def test_journey_commands_validate_and_remove_only_owners_trip():
    db.replace_schedule(74, "bus", [{"stop": ORIGIN, "time": "14:00"}, {"stop": DESTINATION, "time": "14:19"}],
                        start_time="14:00")
    assert "не проходит" in reply_to_command("1", "vk", f"/trip bus 74 | {DESTINATION} | {ORIGIN} | 13:55")
    assert "Формат" in reply_to_command("1", "vk", f"/trip bus 74 | {ORIGIN} | {DESTINATION} | 24:80")
    for _ in range(2):
        assert "сохранена" in reply_to_command("1", "vk", f"/trip bus 74 | {ORIGIN} | {DESTINATION} | 13:55")
    assert reply_to_command("1", "vk", "/trips").count("Автобус №74") == 1
    assert "не найдена" in reply_to_command("1", "telegram", "/trip_remove 1")
    assert "не найдена" in reply_to_command("2", "vk", "/trip_remove 1")
    assert "удалена" in reply_to_command("1", "vk", "/trip_remove 1")


def test_restoration_is_delivered_if_dispatcher_closes_during_delivery(monkeypatch):
    db.replace_schedule(74, "bus", [
        {"stop": ORIGIN, "time": "14:00"}, {"stop": ARENA, "time": "14:05"},
    ], start_time="14:00")
    monkeypatch.setattr(db, "_now", lambda: "2026-12-21T13:55:00")
    reply_to_command("101", "vk", f"/trip автобус 74 | {ORIGIN} | {ARENA} | 13:55")
    item, created = db.save_incident(
        Incident(route=74, transport="bus", reason="Работы", block_from=ORIGIN, block_to=ARENA,
                 start_time=datetime(2026, 12, 21, 13, 55)), "dispatcher",
    )
    messages = []

    async def send(payload):
        messages.extend(payload.values())
        if len(messages) == 1:
            await asyncio.to_thread(incidents.resolve, item.id, "dispatcher")
        return set(payload)

    monkeypatch.setattr(notifier, "send_passenger_messages", send)
    _, outcome = incidents.deliver(item, created)
    assert outcome == "created"
    assert len(messages) == 2
    assert "объезд с одной пересадкой или без неё не найден" in messages[0]
    assert "восстановлено" in messages[1]


def test_report_clusters_match_by_stop_and_shared_route(monkeypatch):
    import report_clusters

    streets = json.loads(
        (Path(__file__).resolve().parents[1] / "data" / "streets.json").read_text(encoding="utf-8")
    )
    db.seed_streets(streets)
    routes = [{"transport": "bus", "route": 74}]
    monkeypatch.setattr(db, "_now", lambda: "2026-12-21T13:50:00")
    first = db.create_proposal("301", "telegram", "Автобусы стоят", "Чистопольская", "Задержка", routes)
    second = db.create_proposal("302", "vk", "ДТП у Татнефть Арены", None, "ДТП", routes)
    with db.get_conn() as connection:
        connection.execute(
            "UPDATE incident_proposals SET block_from=? WHERE id=?", ("Татнефть Арена", second),
        )
    monkeypatch.setattr(db, "_now", lambda: "2026-12-21T13:55:00")
    third = db.create_proposal("303", "telegram", "Автобус 74 сломался", None, "Задержка", routes)
    monkeypatch.setattr(db, "_now", lambda: "2026-12-21T15:30:00")
    db.create_proposal("304", "vk", "ДТП у Татнефть Арены", None, "ДТП", routes)

    matches = report_clusters.suggestions(db.list_proposals())
    assert [candidate["id"] for candidate, _ in matches[first]] == [second, third]
    reasons = {candidate["id"]: why for candidate, why in matches[first]}
    assert "Улица: Чистопольская." in reasons[second]
    assert "Интервал между сообщениями: 0 мин." in reasons[second]
    assert "Общие маршруты: Автобус №74." in reasons[second]
    assert reasons[third] == "Совпали маршруты и описание причины."
    with db.get_conn() as connection:
        row = connection.execute(
            "SELECT * FROM incident_proposals WHERE id=?", (first,),
        ).fetchone()
        assert report_clusters.selected_reports(connection, row, [second, third]) == [
            first, second, third,
        ]


def test_bad_saved_journey_does_not_block_incident(monkeypatch):
    db.replace_schedule(74, "bus", [
        {"stop": ORIGIN, "time": "14:00"}, {"stop": ARENA, "time": "14:05"},
    ], start_time="14:00")
    with db.get_conn() as connection:
        connection.execute(
            "INSERT INTO passenger_journeys "
            "(user_id,platform,transport,route,origin,destination,departure,days_mask) "
            "VALUES (?,?,?,?,?,?,?,?)",
            ("1", "vk", "bus", 74, ORIGIN, ARENA, "bad", 127),
        )
    monkeypatch.setattr(db, "_now", lambda: "2026-12-21T13:55:00")
    item, created = db.save_incident(
        Incident(route=74, transport="bus", reason="Работы", block_from=ORIGIN, block_to=ARENA,
                 start_time=datetime(2026, 12, 21, 13, 55)), "dispatcher",
    )
    assert created and item.id


def test_disruption_respects_commute_weekdays(monkeypatch):
    from journeys import impact_summary

    db.replace_schedule(74, "bus", [
        {"stop": ORIGIN, "time": "14:00"}, {"stop": ARENA, "time": "14:05"},
    ], start_time="14:00")
    with db.get_conn() as connection:
        store_journey(connection, "101", "telegram", "bus", 74, ORIGIN, ARENA, "14:00", days_mask=31)
    for day, expected in [(19, 0), (21, 1)]:
        start = datetime(2026, 12, day, 13, 55)
        monkeypatch.setattr(db, "_now", start.isoformat)
        item, _ = db.save_incident(
            Incident(route=74, transport="bus", reason="Работы", block_from=ORIGIN, block_to=ARENA,
                     start_time=start), "dispatcher",
        )
        assert impact_summary(item.id)["trips"] == expected
        db.resolve_incident(item.id, "dispatcher")


def test_segment_closure_applies_only_to_incident_transport(monkeypatch):
    stops = [{"stop": "А", "time": "12:00"}, {"stop": "Б", "time": "12:05"},
             {"stop": "В", "time": "12:10"}]
    db.replace_schedule(74, "bus", stops, start_time="12:00")
    db.replace_schedule(1, "trolleybus", stops, start_time="12:00")
    monkeypatch.setattr(db, "_now", lambda: "2026-12-21T11:55:00")
    assert "сохранена" in reply_to_command("101", "vk", "/trip автобус 74 | А | В | 11:55")
    assert "сохранена" in reply_to_command("202", "telegram", "/trip троллейбус 1 | А | В | 11:55")
    db.add_subscription("303", "vk", 74, "bus")
    db.add_subscription("404", "telegram", 1, "trolleybus")
    from journeys import impact_summary, notifications

    item, _ = db.save_incident(Incident(route=1, transport="trolleybus", reason="Обрыв сети",
                                        block_from="А", block_to="Б",
                                        start_time=datetime(2026, 12, 21, 11, 55)), "dispatcher")
    assert journeys.segment_routes(item) == [("trolleybus", 1)]
    assert set(notifications(item)) == {("telegram", "202")}
    assert incidents._segment_subscriber_messages(item) == {
        ("telegram", "404"): "Троллейбус №1. Обрыв сети",
    }
    summary = impact_summary(item.id)
    assert (summary["passengers"], summary["trips"]) == (1, 1)
