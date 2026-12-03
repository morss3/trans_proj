from types import SimpleNamespace

import pytest

import graph as graph_module
from agent import _AgentAdapter


def _state(text: str) -> dict:
    return {
        "messages": [("user", text)],
        "user_id": "user-1",
        "platform": "telegram",
        "intent": "faq",
        "route": None,
        "transport": None,
        "tool_result": None,
        "response": None,
        "escalated": False,
        "ticket_id": None,
        "confidence": 0.0,
    }


@pytest.mark.parametrize(
    ("text", "expected_intent", "expected_route", "expected_transport"),
    [
        ("Почему трамвай 5 стоит?", "incident", 5, "tram"),
        ("Во сколько автобус 10?", "schedule", 10, "bus"),
        ("Как подписаться на уведомления?", "faq", None, None),
        ("Какая погода?", "off_topic", None, None),
    ],
)
def test_classify_intent_keywords(
    text: str,
    expected_intent: str,
    expected_route: int | None,
    expected_transport: str | None,
) -> None:
    classified = graph_module.classify_intent(_state(text))

    assert graph_module.route_by_intent({**_state(text), **classified}) == expected_intent
    assert classified["route"] == expected_route
    assert classified["transport"] == expected_transport


def test_off_topic_does_not_call_llm(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail_if_called():
        raise AssertionError("LLM must not be initialized for off-topic input")

    monkeypatch.setattr(graph_module, "create_openrouter_model", fail_if_called)

    result = graph_module.classify_intent(_state("Какая погода?"))

    assert result["intent"] == "off_topic"


def test_incident_falls_back_to_faq(monkeypatch: pytest.MonkeyPatch) -> None:
    faq_calls: list[bool] = []
    monkeypatch.setattr(
        graph_module,
        "classify_intent",
        lambda state: {
            "intent": "incident",
            "route": 5,
            "transport": "tram",
            "confidence": 1.0,
        },
    )
    monkeypatch.setattr(
        graph_module,
        "get_active_incidents",
        SimpleNamespace(invoke=lambda arguments: []),
    )

    def handle_faq(state: dict) -> dict:
        faq_calls.append(True)
        return {"tool_result": "FAQ fallback"}

    monkeypatch.setattr(graph_module, "handle_faq", handle_faq)
    monkeypatch.setattr(
        graph_module,
        "formulate_answer",
        lambda state: {"response": state["tool_result"], "escalated": False},
    )

    result = graph_module.build_graph().invoke(_state("Почему трамвай 5 стоит?"))

    assert faq_calls == [True]
    assert result["response"] == "FAQ fallback"


def test_escalation_creates_ticket(monkeypatch: pytest.MonkeyPatch) -> None:
    tickets: list[tuple[str, str, str]] = []
    monkeypatch.setattr(
        graph_module,
        "classify_intent",
        lambda state: {
            "intent": "faq",
            "route": None,
            "transport": None,
            "confidence": 1.0,
        },
    )
    monkeypatch.setattr(
        graph_module,
        "search_incidents",
        SimpleNamespace(invoke=lambda arguments: "Информация найдена"),
    )
    monkeypatch.setattr(
        graph_module,
        "formulate_answer",
        lambda state: {"response": "Передаю оператору", "escalated": True},
    )
    monkeypatch.setattr(
        graph_module,
        "mock_create_ticket",
        lambda user_id, platform, text: tickets.append(
            (user_id, platform, text)
        )
        or 42,
    )

    result = graph_module.build_graph().invoke(_state("Помогите с маршрутом"))

    assert result["escalated"] is True
    assert result["ticket_id"] == 42
    assert result["response"] == "Передаю оператору, он свяжется с вами."
    assert tickets == [("user-1", "telegram", "Помогите с маршрутом")]


def test_agent_adapter_backward_compat() -> None:
    adapter = _AgentAdapter(
        SimpleNamespace(
            invoke=lambda state, config=None: {"response": "Ответ готов"}
        )
    )

    result = adapter.invoke({"messages": [("user", "привет")]})

    assert result["messages"][-1].content == "Ответ готов"
