from types import SimpleNamespace

import pytest

from contract import AgentResponse, Incident, ParsedEvent
import core
import rag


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
        lambda route, transport, message, *, incident: calls.append((route, transport, message, incident.id)) or 1,
    )

    incident = core.confirm_incident(event, "dispatcher-1")
    same_incident = core.confirm_incident(event, "dispatcher-2")

    assert same_incident.id == incident.id
    assert calls == [
        (7, "bus", f"Задержка на маршруте 7: {incident.reason}", incident.id)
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
    store = SimpleNamespace(similarity_search_with_score=lambda query, k, filter: [(document, 0.87)])
    monkeypatch.setattr(rag, "get_vector_store", lambda: store)

    results = core.rag_search("Почему бывает задержка?")

    assert results == [
        {
            "text": "Причины задержек",
            "score": 0.87,
            "metadata": {"type": "faq", "topic": "причины задержек"},
        }
    ]
