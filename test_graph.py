from types import SimpleNamespace

import pytest

import graph as graph_module
from agent import _AgentAdapter
from contract import AgentResponse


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

    monkeypatch.setattr(graph_module, "create_opencode_model", fail_if_called)

    result = graph_module.classify_intent(_state("Какая погода?"))

    assert result["intent"] == "off_topic"


def test_low_confidence_off_topic_uses_formulate_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class FakeClassifier:
        def with_structured_output(
            self, schema: type[graph_module.IntentClassification]
        ) -> "FakeClassifier":
            assert schema is graph_module.IntentClassification
            return self

        def invoke(self, messages: list) -> graph_module.IntentClassification:
            return graph_module.IntentClassification(
                intent="off_topic",
                route=None,
                transport=None,
                confidence=0.4,
            )

    monkeypatch.setattr(graph_module, "create_opencode_model", FakeClassifier)

    result = graph_module.classify_intent(_state("Маршрутная карта?"))

    assert result["intent"] == "faq"
    assert result["confidence"] == 0.4


def test_schedule_reads_sqlite(monkeypatch: pytest.MonkeyPatch) -> None:
    from db import replace_schedule

    replace_schedule(5, "tram", [{"stop": "Вокзал", "time": "06:00"}])
    monkeypatch.setattr(
        graph_module,
        "formulate_answer",
        lambda state: {"response": state["tool_result"], "escalated": False},
    )

    result = graph_module.build_graph().invoke(_state("Во сколько трамвай 5?"))

    assert result["response"] == "Вокзал — 06:00"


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
        "create_ticket",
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


class _FakeStructuredModel:
    """Мок OpenCode-модели со структурированным ответом."""

    def __init__(self, result: graph_module.FormulateResult) -> None:
        self.result = result

    def with_structured_output(
        self,
        schema: type[graph_module.FormulateResult],
        method: str,
    ) -> "_FakeStructuredModel":
        assert schema is graph_module.FormulateResult
        assert method == "json_mode"
        return self

    def invoke(self, messages: list) -> graph_module.FormulateResult:
        return self.result


def _install_formulate_result(
    monkeypatch: pytest.MonkeyPatch,
    answer: str = "Трамвай 5 стоит на проспекте Ленина из-за ДТП.",
    needs_escalation: bool = False,
) -> None:
    result = graph_module.FormulateResult(
        answer=answer,
        needs_escalation=needs_escalation,
        reasoning="Тестовый результат.",
    )
    monkeypatch.setattr(
        graph_module,
        "create_opencode_model",
        lambda: _FakeStructuredModel(result),
    )


def test_no_false_escalation_normal_incident(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_formulate_result(monkeypatch)
    monkeypatch.setattr(
        graph_module,
        "get_active_incidents",
        SimpleNamespace(
            invoke=lambda arguments: "ДТП на проспекте Ленина, трамвай 5 стоит."
        ),
    )
    monkeypatch.setattr(
        graph_module,
        "create_ticket",
        lambda *arguments: pytest.fail("Для обычного вопроса тикет не нужен."),
    )

    result = graph_module.build_graph().invoke(
        _state("Почему трамвай 5 стоит на Ленина?")
    )

    assert result["escalated"] is False
    assert result["ticket_id"] is None
    assert "ДТП" in result["response"]
    assert "Ленина" in result["response"]
    assert "Передаю оператору" not in result["response"]


def test_no_false_escalation_faq(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_formulate_result(monkeypatch, answer="Причины задержек указаны в базе знаний.")
    monkeypatch.setattr(
        graph_module,
        "search_incidents",
        SimpleNamespace(invoke=lambda arguments: "Причины задержек указаны в базе знаний."),
    )

    result = graph_module.build_graph().invoke(_state("Какие причины задержек?"))

    assert result["escalated"] is False
    assert result["ticket_id"] is None


def test_real_escalation_dissatisfied(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_formulate_result(monkeypatch, answer="Проверяю информацию.")
    monkeypatch.setattr(
        graph_module,
        "search_incidents",
        SimpleNamespace(invoke=lambda arguments: "Информация найдена."),
    )
    monkeypatch.setattr(graph_module, "create_ticket", lambda *arguments: 42)

    result = graph_module.build_graph().invoke(
        _state("вы врёте, ужасный сервис, жалоба!")
    )

    assert result["escalated"] is True
    assert result["ticket_id"] == 42


def test_escalation_structured_output(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_formulate_result(
        monkeypatch,
        answer="Эту информацию можно уточнить у оператора.",
        needs_escalation=False,
    )
    state = {
        **_state("Почему трамвай 5 стоит?"),
        "tool_result": "ДТП на Ленина.",
        "confidence": 1.0,
    }

    result = graph_module.formulate_answer(state)

    assert "оператора" in result["response"]
    assert result["escalated"] is False


def test_low_classifier_confidence_escalates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_formulate_result(monkeypatch, needs_escalation=False)
    state = {
        **_state("Проверьте ситуацию с маршрутом."),
        "tool_result": "ДТП на Ленина.",
        "confidence": 0.49,
    }

    result = graph_module.formulate_answer(state)

    assert result["escalated"] is True


def test_ask_no_false_escalation(monkeypatch: pytest.MonkeyPatch) -> None:
    import core

    monkeypatch.setattr(
        core,
        "graph",
        SimpleNamespace(
            invoke=lambda state: {
                "response": "Эту информацию можно уточнить у оператора.",
                "escalated": False,
                "ticket_id": None,
            }
        ),
    )

    response: AgentResponse = core.ask(
        "u1", "telegram", "Почему трамвай 5 стоит?"
    )

    assert response.escalated is False
    assert response.ticket_id is None
