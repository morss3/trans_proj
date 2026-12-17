from datetime import datetime
from types import SimpleNamespace

import pytest

import event_parser as parser


def sample(**changes):
    fields = dict(incident=True, multiple=False, route=5, transport="tram",
                  reason="Ремонт", confidence=.9)
    return parser.ParsedEventSchema(**(fields | changes))


@pytest.mark.parametrize("changes,warning", [
    ({"transport": None}, "вид транспорта"),
    ({"route": None}, "номер маршрута"),
    ({"route": 999}, "справочнике"),
    ({"confidence": .2}, "Низкая"),
    ({"start": "14:00", "end": "12:00"}, "Время"),
    ({"start": "25:00"}, "Время"),
])
def test_warnings(monkeypatch, changes, warning):
    monkeypatch.setenv("DISPATCHER_ROUTES", '{"tram":[5]}')
    monkeypatch.setattr(parser, "extract", lambda *args: sample(**changes))
    event = parser.process_event("Ремонт", "test")
    assert warning in event.warning
    if "route" in changes:
        assert event.route == 0


@pytest.mark.parametrize("changes", [{"multiple": True}, {"incident": False}])
def test_reject(monkeypatch, changes):
    monkeypatch.setattr(parser, "extract", lambda *args: sample(**changes))
    with pytest.raises(ValueError):
        parser.process_event("Пример", "test")


@pytest.mark.parametrize("changes,end", [
    ({"start": "23:50", "duration_minutes": 30}, "2027-01-01T00:20"),
    ({"start": "23:50", "end": "00:05"}, "2027-01-01T00:05"),
    ({"start": "13:00", "remaining_minutes": 20}, "2026-12-31T14:20"),
    ({"end": "2027-01-02T11:00"}, "2027-01-02T11:00"),
])
def test_clock(changes, end):
    _, finish = parser.times(sample(**changes), datetime(2026, 12, 31, 14))
    assert finish == datetime.fromisoformat(end)


def test_malformed_response(monkeypatch):
    result = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="not-json"))])
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=lambda **kw: result)))
    model = SimpleNamespace(model_name="test", root_client=SimpleNamespace(with_options=lambda **kw: client))
    monkeypatch.setattr(parser, "create_opencode_model", lambda: model)
    with pytest.raises(parser.ParserUnavailable):
        parser.process_event("Трамвай 5 стоит", "test")
