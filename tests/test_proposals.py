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
    entries = json.loads((Path(__file__).resolve().parents[1] / "data/streets.json").read_text())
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
