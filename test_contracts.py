import importlib
import os
from collections.abc import Iterator
from types import SimpleNamespace

import pytest

from contract import AgentResponse, Incident, ParsedEvent
from mocks import clear_mocks

_api_key = os.environ.get("OPENCODE_API_KEY")
if not _api_key:
    os.environ["OPENCODE_API_KEY"] = "test-key"
try:
    core = importlib.import_module("core")
finally:
    if not _api_key:
        os.environ.pop("OPENCODE_API_KEY", None)


@pytest.fixture(autouse=True)
def reset_mocks() -> Iterator[None]:
    clear_mocks()
    yield
    clear_mocks()


def test_ask_returns_agent_response(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        core.graph,
        "invoke",
        lambda state: {
            "response": "Сведения найдены.",
            "escalated": False,
            "ticket_id": None,
        },
    )

    response = core.ask("user-1", "telegram", "Есть задержка?")

    assert isinstance(response, AgentResponse)
    assert response.text == "Сведения найдены."
    assert response.escalated is False
    assert response.ticket_id is None


def test_ask_escalation_creates_ticket(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        core.graph,
        "invoke",
        lambda state: {
            "response": "Передаю оператору, он свяжется с вами.",
            "escalated": True,
            "ticket_id": 42,
        },
    )

    response = core.ask("user-1", "vk", "Помогите!")

    assert response.escalated is True
    assert response.ticket_id == 42


def test_confirm_and_resolve(monkeypatch: pytest.MonkeyPatch) -> None:
    event = ParsedEvent(
        route=5,
        transport="tram",
        reason="ДТП на Ленина",
        confidence=0.95,
        raw_text="ДТП на Ленина, трамвай 5 стоит",
    )
    monkeypatch.setattr(core, "_impl", lambda raw_text, dispatcher_id: event)
    parsed = core.process_event(event.raw_text, "dispatcher-1")

    incident = core.confirm_incident(parsed, "dispatcher-1")
    assert incident.id is not None
    resolved = core.resolve_incident(incident.id, "dispatcher-1")

    assert isinstance(incident, Incident)
    assert resolved.status == "resolved"


def test_confirm_calls_notify(monkeypatch: pytest.MonkeyPatch) -> None:
    event = ParsedEvent(
        route=7,
        transport="bus",
        reason="Плановые работы",
        confidence=0.9,
        raw_text="Плановые работы, автобус 7",
    )
    calls = []
    monkeypatch.setattr(
        core,
        "notify_subscribers",
        lambda route, transport, message: calls.append((route, transport, message)) or 1,
    )

    incident = core.confirm_incident(event, "dispatcher-1")

    assert calls == [
        (7, "bus", f"Задержка на маршруте 7: {incident.reason}")
    ]


def test_get_active_incidents_returns_list() -> None:
    incidents = core.get_active_incidents(5, "tram")

    assert isinstance(incidents, list)
    assert all(isinstance(incident, Incident) for incident in incidents)


def test_rag_search_returns_dicts(monkeypatch: pytest.MonkeyPatch) -> None:
    document = SimpleNamespace(
        page_content="Причины задержек",
        metadata={"type": "faq", "topic": "причины задержек"},
    )
    monkeypatch.setattr(
        core.vector_store,
        "similarity_search_with_score",
        lambda query, k, filter: [(document, 0.87)],
    )

    results = core.rag_search("Почему бывает задержка?")

    assert results == [
        {
            "text": "Причины задержек",
            "score": 0.87,
            "metadata": {"type": "faq", "topic": "причины задержек"},
        }
    ]
