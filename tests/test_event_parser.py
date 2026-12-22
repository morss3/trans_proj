from datetime import datetime
from types import SimpleNamespace

import pytest

import db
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


def test_all_routes_expands_from_schedule(monkeypatch):
    monkeypatch.setenv("DISPATCHER_ROUTES", '{"tram":[3,5,8]}')
    for route in (3, 5, 8):
        db.replace_schedule(route, "tram", [{"stop": f"S{route}", "time": "06:00"}])
    parsed = sample(
        route=None,
        transport="tram",
        multiple=True,
        all_routes=True,
        reason="Обрыв контактной сети остановил трамваи",
    )
    monkeypatch.setattr(parser, "extract", lambda *args: parsed)

    event = parser.process_event(
        "Обрыв контактных сетей и поэтому все трамваи стоят", "dispatcher"
    )

    assert event.route == 3 and event.transport == "tram"
    assert event.affected_routes == [("tram", 3), ("tram", 5), ("tram", 8)]


def test_all_routes_requires_schedule_and_admin_group_limit(monkeypatch):
    monkeypatch.setenv("DISPATCHER_ROUTES", '{"tram":[]}')
    parsed = sample(route=None, transport="tram", multiple=True, all_routes=True)
    monkeypatch.setattr(parser, "extract", lambda *args: parsed)
    with pytest.raises(ValueError, match="не найдены"):
        parser.process_event("Все трамваи стоят", "dispatcher")

    monkeypatch.setenv("DISPATCHER_ROUTES", '{"tram":[' + ",".join(map(str, range(1, 22))) + "]}")
    for route in range(1, 22):
        db.replace_schedule(route, "tram", [{"stop": str(route), "time": "06:00"}])
    with pytest.raises(ValueError, match="не более 20"):
        parser.process_event("Все трамваи стоят", "dispatcher")


@pytest.mark.parametrize(
    ("all_transports", "multiple"), [(True, True), (False, False)]
)
def test_all_routes_without_transport_expands_all_available_modes(
    monkeypatch, all_transports, multiple
):
    for transport, routes in {
        "bus": (3, 10), "tram": (5,), "trolleybus": (7,),
    }.items():
        monkeypatch.setenv(
            "DISPATCHER_ROUTES",
            '{"bus":[3,10],"tram":[5],"trolleybus":[7]}',
        )
        for route in routes:
            db.replace_schedule(route, transport, [{"stop": str(route), "time": "06:00"}])
    parsed = sample(
        route=None,
        transport=None,
        multiple=multiple,
        all_transports=all_transports,
    )
    monkeypatch.setattr(parser, "extract", lambda *args: parsed)

    event = parser.process_event("Все маршруты опаздывают на 20 минут", "dispatcher")

    assert set(event.affected_routes) == {
        ("bus", 3), ("bus", 10), ("tram", 5), ("trolleybus", 7),
    }


@pytest.mark.parametrize("changes,end", [
    ({"start": "23:50", "duration_minutes": 30}, "2027-01-01T00:20"),
    ({"start": "23:50", "end": "00:05"}, "2027-01-01T00:05"),
    ({"start": "13:00", "remaining_minutes": 20}, "2026-12-31T14:20"),
    ({"end": "2027-01-02T11:00"}, "2027-01-02T11:00"),
])
def test_clock(changes, end):
    _, finish = parser.times(sample(**changes), datetime(2026, 12, 31, 14))
    assert finish == datetime.fromisoformat(end)


def test_llm_block_fields_are_parsed(monkeypatch):
    parsed = sample(block_from="Остановка А", block_to="Остановка Б")
    monkeypatch.setattr(parser, "extract", lambda *args: parsed)
    event = parser.process_event("Автобусы 5 не ходят от остановки А до остановки Б", "test")
    assert event.block_from == "Остановка А" and event.block_to == "Остановка Б"


def test_single_route_from_affected_list_is_accepted(monkeypatch):
    parsed = sample(
        route=None, transport=None, multiple=False, reason="ДТП",
        affected_routes=[{"transport": "bus", "route": 74}],
    )
    monkeypatch.setattr(parser, "extract", lambda *args: parsed)
    event = parser.process_event("Автобус 74 стоит из-за ДТП", "test")
    assert event.route == 74 and event.transport == "bus"
    assert event.affected_routes == []


def test_malformed_response(monkeypatch):
    result = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="not-json"))])
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=lambda **kw: result)))
    model = SimpleNamespace(model_name="test", root_client=SimpleNamespace(with_options=lambda **kw: client))
    monkeypatch.setattr(parser, "create_opencode_model", lambda: model)
    with pytest.raises(parser.ParserUnavailable):
        parser.process_event("Трамвай 5 стоит", "test")
