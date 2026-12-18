"""Проверки справочника и автозаполнения без доступа к модели."""

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import db
import event_parser
from main import app


@pytest.fixture()
def street_directory():
    path = Path(__file__).resolve().parents[1] / "data" / "streets.json"
    entries = json.loads(path.read_text(encoding="utf-8"))
    db.seed_streets(entries)
    return entries


def test_find_routes_by_street_exact(street_directory):
    assert db.find_routes_by_street(" ул. Чистопольская ") == [
        {"route": 74, "transport": "bus"},
        {"route": 75, "transport": "bus"},
        {"route": 1, "transport": "trolleybus"},
    ]
    with db.get_conn() as connection:
        initial = connection.execute("SELECT COUNT(*) FROM streets").fetchone()[0]
    db.seed_streets(street_directory)
    with db.get_conn() as connection:
        assert connection.execute("SELECT COUNT(*) FROM streets").fetchone()[0] == initial


def test_find_routes_by_street_typo(street_directory):
    assert db.lookup_street("Чистапольской")[0] == "Чистопольская"
    assert db.find_routes_by_street("Чистапольская") == db.find_routes_by_street("Чистопольская")


def test_find_routes_by_street_unknown(street_directory):
    assert db.find_routes_by_street("Несуществующая улица") == []


def test_process_event_extracts_street(street_directory, monkeypatch):
    monkeypatch.delenv("DISPATCHER_ROUTES", raising=False)
    monkeypatch.setattr(event_parser, "extract", lambda *_: event_parser.ParsedEventSchema(
        incident=True, multiple=False, reason="ДТП", street="Чистапольской",
        transport="bus", confidence=0.9,
    ))
    event = event_parser.process_event("ДТП на Чистапольской", "dispatcher_test")
    assert event.street == "Чистопольская"
    assert event.affected_routes == [("bus", 74), ("bus", 75)]
    assert event.street_inferred

    with TestClient(app) as client:
        response = client.get("/admin/api/street_routes", params={"street": "Чистапольской"})
        assert response.json()["street"] == "Чистопольская"
        response = client.post("/admin/incidents/parse", data={"raw_text": "ДТП на Чистапольской"})
        assert response.status_code == 200
        assert 'name="street" id="street" maxlength="120" value="Чистопольская"' in response.text
        assert 'name="route" value="74"' in response.text
        assert 'name="selected" value="0" checked' not in response.text
    assert db.get_all_active_incidents() == []
