"""Пассажирские предложения попадают в реестр только после модерации."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import core
import db
import graph
from main import app


def test_create_list_and_reject_proposal():
    identifier = db.create_proposal("u1", "vk", "Автобус сломался", reason="Поломка")
    proposal, = db.list_proposals()
    assert proposal["id"] == identifier and proposal["affected_routes"] == []
    assert db.get_all_active_incidents() == []
    assert db.reject_proposal(identifier, "dispatcher")
    assert db.list_proposals() == []
    rejected, = db.list_proposals("rejected")
    assert rejected["reviewed_by"] == "dispatcher" and rejected["reviewed_at"]
    assert not db.reject_proposal(identifier, "dispatcher")
    with pytest.raises(ValueError):
        db.approve_proposal(identifier, "dispatcher", routes=[{"route": 74, "transport": "bus"}])
    assert db.get_all_active_incidents() == []


def test_dispatcher_approves_only_selected_route_and_notifies_once(monkeypatch):
    monkeypatch.delenv("DISPATCHER_ROUTES", raising=False)
    db.add_subscription("subscriber", "telegram", 74, "bus")
    db.add_subscription("other", "vk", 75, "bus")
    sent = []

    def notify(route, kind, message, *, incident):
        assert incident.route == route
        sent.append((route, kind, message))
        return 1

    monkeypatch.setattr(core, "notify_subscribers", notify)
    identifier = db.create_proposal("u1", "telegram", "Вижу ДТП", "Чистопольская", "ДТП", [
        {"route": 74, "transport": "bus"}, {"route": 75, "transport": "bus"},
    ])
    with TestClient(app) as client:
        assert "Предложения (1)" in client.get("/admin/").text
        assert "Чистопольская" in client.get("/admin/proposals").text
        url = f"/admin/proposals/{identifier}/approve"
        assert client.post(url).status_code == 422
        assert client.post(url, data={"selected": "bus:74"}, follow_redirects=False).status_code == 303
        assert client.post(url, data={"selected": "bus:74"}).status_code == 422
    saved, = db.get_all_active_incidents()
    assert saved.route == 74 and saved.street == "Чистопольская"
    assert len(sent) == 1 and sent[0][:2] == (74, "bus")
    assert db.list_proposals("approved")[0]["reviewed_by"] == "dispatcher_1"


@pytest.mark.parametrize("platform", ["telegram", "vk"])
def test_graph_passenger_report_seeds_proposal_only(platform, monkeypatch):
    entries = json.loads((Path(__file__).resolve().parents[1] / "data/streets.json").read_text(encoding="utf-8"))
    db.seed_streets(entries)
    answer = graph.IntentClassification(
        intent="user_report", confidence=0.98, street="Чистапольская",
        report_reason="ДТП", transport="bus",
    )
    monkeypatch.setattr(graph, "create_opencode_model", lambda: SimpleNamespace(
        with_structured_output=lambda _: SimpleNamespace(invoke=lambda _: answer),
    ))
    reply = core.ask("u2", platform, "Вижу ДТП на Чистапольской, автобусы стоят")
    assert "диспетчеру" in reply.text and "Автобус №74" in reply.text
    proposal, = db.list_proposals()
    assert proposal["street"] == "Чистопольская" and proposal["platform"] == platform
    assert {item["route"] for item in proposal["affected_routes"]} == {74, 75}
    assert db.get_all_active_incidents() == []


def test_passenger_status_only_shows_own_messages_in_same_platform(monkeypatch):
    pending = db.create_proposal("u1", "telegram", "Сообщение на проверке")
    rejected = db.create_proposal("u1", "telegram", "Отклонённое сообщение")
    approved = db.create_proposal("u1", "telegram", "Подтверждённое сообщение", reason="Задержка",
                                  affected_routes=[{"route": 74, "transport": "bus"}])
    other_user = db.create_proposal("u2", "telegram", "Другое сообщение", "Чужая улица")
    other_platform = db.create_proposal("u1", "vk", "Сообщение в ВК", "Другая улица")
    db.reject_proposal(rejected, "dispatcher")
    db.approve_proposal(approved, "dispatcher")

    status_text = core.ask("u1", "telegram", "/status").text
    assert f"№{pending} — на проверке" in status_text
    assert f"№{rejected} — отклонено" in status_text
    assert f"№{approved} — подтверждено" in status_text
    for identifier in (other_user, other_platform):
        assert f"№{identifier}" not in status_text
        assert "не найдено" in core.ask("u1", "telegram", f"/status {identifier}").text

    model_result = graph.IntentClassification(intent="show_report_status", confidence=0.98, report_id=approved)
    monkeypatch.setattr(graph, "create_opencode_model", lambda: SimpleNamespace(
        with_structured_output=lambda _: SimpleNamespace(invoke=lambda _: model_result),
    ))
    assert "подтверждено" in core.ask("u1", "telegram", f"Что с моим сообщением №{approved}?").text


@pytest.mark.parametrize("platform", ["telegram", "vk"])
def test_incomplete_report_waits_for_location_then_creates_one_proposal(platform, monkeypatch):
    db.seed_streets([{"street": "Чистопольская", "stops": ["Татнефть Арена"],
                      "routes": [{"route": 74, "transport": "bus"}]}])

    def classify(messages):
        text = messages[-1].content
        if text == "Автобус сломался":
            return graph.IntentClassification(
                intent="user_report", confidence=0.95, report_reason="Поломка", transport="bus",
            )
        if text == "На Чистопольской":
            return graph.IntentClassification(intent="off_topic", confidence=0.8)
        context = json.loads(text)
        assert context["черновик"]["raw_text"] == "Автобус сломался"
        if context["новое_сообщение"] == "Покажи подписки":
            return graph.IntentClassification(intent="show_subscriptions", confidence=0.98)
        return graph.IntentClassification(
            intent="user_report", confidence=0.98, street="Чистопольская", continues_report=True,
        )

    monkeypatch.setattr(graph, "create_opencode_model", lambda: SimpleNamespace(
        with_structured_output=lambda _: SimpleNamespace(invoke=classify),
    ))
    assert "На какой улице" in core.ask("u1", platform, "Автобус сломался").text
    assert db.list_proposals() == []
    core.ask("u1", platform, "Покажи подписки")
    core.ask("u2", platform, "На Чистопольской")
    assert db.list_proposals() == [] and db.get_report_draft("u1", platform)

    reply = core.ask("u1", platform, "На Чистопольской").text
    proposal, = db.list_proposals()
    assert proposal["reason"] == "Поломка" and proposal["street"] == "Чистопольская"
    assert proposal["raw_text"] == "Автобус сломался\nУточнение: На Чистопольской"
    assert f"/status {proposal['id']}" in reply and "Автобус №74" in reply
    assert db.get_report_draft("u1", platform) is None
    core.ask("u1", platform, "На Чистопольской")
    assert len(db.list_proposals()) == 1 and db.get_all_active_incidents() == []


def test_same_passenger_repeated_report_merges_into_one_proposal(monkeypatch):
    monkeypatch.setattr(db, "_now", lambda: "2026-12-21T21:54:20")
    first = db.create_proposal(
        "287556381", "vk",
        "хочу сообщить о дтп\nУточнение: на остановке тукая обрыв сети",
        None, "обрыв сети",
    )
    monkeypatch.setattr(db, "_now", lambda: "2026-12-21T21:57:02")
    second = db.create_proposal(
        "287556381", "vk",
        "хочу дополнить\nУточнение: на остановке тукая обрыв сети и все троллейбусы встали",
        "Татарстан", "обрыв сети, все троллейбусы встали",
        [{"transport": "trolleybus", "route": 1}],
        block_from="Улица Г.Тукая", corrected="На остановке «Улица Г.Тукая» обрыв сети.",
    )
    assert second == first
    proposal, = db.list_proposals()
    assert proposal["street"] == "Татарстан" and "Дополнение:" in proposal["raw_text"]
    assert proposal["reason"] == "обрыв сети, все троллейбусы встали"
    assert proposal["affected_routes"] == [{"transport": "trolleybus", "route": 1}]
    assert proposal["block_from"] == "Улица Г.Тукая" and proposal["corrected"]


def test_graph_report_finds_stop_from_schedule_and_llm_fields(monkeypatch):
    entries = json.loads((Path(__file__).resolve().parents[1] / "data/streets.json").read_text(encoding="utf-8"))
    db.seed_streets(entries)
    db.replace_schedule(74, "bus", [
        {"stop": "Старо-Татарская слобода", "time": "14:00"},
        {"stop": "Улица Г.Тукая", "time": "14:05"},
        {"stop": "Улица Тинчурина", "time": "14:10"},
    ], start_time="14:00")
    answer = graph.IntentClassification(
        intent="user_report", confidence=0.95, report_stop="тукая",
        report_reason="обрыв сети", block_from="тукая",
        corrected="На остановке «Улица Г.Тукая» обрыв сети.",
    )
    monkeypatch.setattr(graph, "create_opencode_model", lambda: SimpleNamespace(
        with_structured_output=lambda _: SimpleNamespace(invoke=lambda _: answer),
    ))
    reply = core.ask("u3", "vk", "на остановке тукая обрыв сети")
    assert "Автобус №74" in reply.text
    proposal, = db.list_proposals()
    assert proposal["street"] == "Татарстан"
    assert proposal["block_from"] == "Улица Г.Тукая"
    assert proposal["corrected"] == "На остановке «Улица Г.Тукая» обрыв сети."
    assert {"route": 74, "transport": "bus"} in proposal["affected_routes"]


def test_graph_report_accepts_landmark_from_llm(monkeypatch):
    answer = graph.IntentClassification(
        intent="user_report", confidence=0.95,
        street="ТРК Тандем", report_reason="ДТП, движение транспорта затруднено",
    )
    monkeypatch.setattr(graph, "create_opencode_model", lambda: SimpleNamespace(
        with_structured_output=lambda _: SimpleNamespace(invoke=lambda _: answer),
    ))
    reply = core.ask("u6", "telegram", "дтп у трк тандем движение транспорта затруднено")
    assert "диспетчеру" in reply.text
    proposal, = db.list_proposals()
    assert proposal["street"] == "ТРК Тандем"
    assert proposal["reason"] == "ДТП, движение транспорта затруднено"


def test_approve_multiple_routes_with_segment():
    db.replace_schedule(74, "bus", [
        {"stop": 'СК "Олимп"', "time": "14:09"},
        {"stop": "Улица Четаева", "time": "14:19"},
    ], start_time="14:09")
    db.replace_schedule(75, "bus", [
        {"stop": 'СК "Олимп"', "time": "14:14"},
        {"stop": "Авторынок", "time": "14:19"},
    ], start_time="14:14")
    db.replace_schedule(1, "trolleybus", [
        {"stop": 'СК "Олимп"', "time": "14:07"},
        {"stop": "Улица Четаева", "time": "14:16"},
    ], start_time="14:07")
    identifier = db.create_proposal("u7", "vk", "Обрыв КС на Чистопольской", "Чистопольская", "Обрыв КС", [
        {"transport": "bus", "route": 74}, {"transport": "bus", "route": 75},
        {"transport": "trolleybus", "route": 1},
    ])
    with TestClient(app) as client:
        response = client.post(
            f"/admin/proposals/{identifier}/approve",
            data={"selected": ["bus:74", "bus:75", "trolleybus:1"],
                  "block_from": "ск олимп", "block_to": "улица четаева",
                  "start_time": "2026-12-21T14:00"},
            follow_redirects=False,
        )
        assert response.status_code == 303
    rows = {(item.transport, item.route): item for item in db.get_all_active_incidents()}
    assert set(rows) == {("bus", 74), ("bus", 75), ("trolleybus", 1)}
    assert rows[("bus", 74)].block_from == 'СК "Олимп"'
    assert rows[("trolleybus", 1)].block_from == 'СК "Олимп"'
    assert rows[("bus", 75)].block_from is None
    assert all(item.group_id == f"proposal:{identifier}" for item in rows.values())


def test_all_transport_report_expands_schedule_routes(monkeypatch):
    for route in (1, 2):
        db.replace_schedule(route, "trolleybus", [{"stop": f"S{route}", "time": "06:00"}])
    answer = graph.IntentClassification(
        intent="user_report", confidence=0.95, report_stop="Тукая",
        report_reason="обрыв сети", transport="trolleybus", report_all_routes=True,
    )
    monkeypatch.setattr(graph, "create_opencode_model", lambda: SimpleNamespace(
        with_structured_output=lambda _: SimpleNamespace(invoke=lambda _: answer),
    ))
    core.ask("u4", "vk", "на остановке тукая обрыв сети и все троллейбусы встали")
    proposal, = db.list_proposals()
    assert {item["route"] for item in proposal["affected_routes"]} == {1, 2}


def test_proposals_page_uses_llm_segment_fields(monkeypatch):
    import db as database
    database.replace_schedule(74, "bus", [
        {"stop": "Старо-Татарская слобода", "time": "14:00"},
        {"stop": "Улица Г.Тукая", "time": "14:05"},
        {"stop": "Улица Тинчурина", "time": "14:10"},
    ], start_time="14:00")
    database.create_proposal(
        "u5", "vk", "на остановке тукая обрыв сети", "Татарстан", "обрыв сети",
        [{"transport": "bus", "route": 74}],
        block_from="Улица Г.Тукая", block_to="Улица Тинчурина",
        corrected="На остановке «Улица Г.Тукая» обрыв сети.",
    )
    with TestClient(app) as client:
        page = client.get("/admin/proposals").text
    assert 'value="Улица Г.Тукая"' in page and 'value="Улица Тинчурина"' in page
    assert "Понятно: На остановке «Улица Г.Тукая» обрыв сети." in page
    assert "Участок из сообщения найден в расписании." in page


def test_cancelled_and_expired_drafts_cannot_be_submitted(monkeypatch):
    initial = "2026-12-18T10:00:00"
    monkeypatch.setattr(db, "_now", lambda: initial)
    db.save_report_draft("u1", "vk", {"raw_text": "Автобус сломался"})
    draft = db.get_report_draft("u1", "vk")
    assert "нет незавершённого" in core.ask("u1", "telegram", "/cancel_report").text
    assert "отменён" in core.ask("u1", "vk", "/cancel_report").text
    with pytest.raises(db.StaleReportDraft):
        db.create_proposal("u1", "vk", "Уточнение", draft_token=draft["token"])

    db.save_report_draft("u1", "vk", {"raw_text": "Вижу ДТП"})
    draft = db.get_report_draft("u1", "vk")
    monkeypatch.setattr(db, "_now", lambda: "2026-12-18T10:30:01")
    assert db.get_report_draft("u1", "vk") is None
    with pytest.raises(db.StaleReportDraft):
        db.create_proposal("u1", "vk", "Уточнение", draft_token=draft["token"])
    assert db.list_proposals() == []
