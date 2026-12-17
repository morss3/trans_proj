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
        "destination": None,
        "tool_result": None,
        "response": None,
        "escalated": False,
        "ticket_id": None,
        "confidence": 0.0,
        "wants_operator": False,
        "dissatisfied": False,
        "classification_error": False,
    }

class _FakeIntentModel:
    def __init__(self, result: graph_module.IntentClassification) -> None:
        self.result = result

    def with_structured_output(
        self,
        schema: type[graph_module.IntentClassification],
        *,
        method: str,
    ) -> "_FakeIntentModel":
        assert schema is graph_module.IntentClassification
        assert method == "json_mode"
        return self

    def invoke(self, messages: list) -> graph_module.IntentClassification:
        assert "Нейтральный вопрос" in messages[0].content
        assert "расписание каких маршрутов доступно" in messages[0].content
        assert "до стадиона" in messages[0].content
        assert "destination «Пушкина»" in messages[0].content
        return self.result


@pytest.mark.parametrize(
    ("text", "expected_intent", "expected_route", "expected_transport", "expected_destination"),
    [
        ("Почему трамвай 5 стоит?", "incident", 5, "tram", None),
        ("Где пятый трамвай?", "incident", 5, "tram", None),
        ("Во сколько автобус 10?", "schedule", 10, "bus", None),
        ("Расписание каких маршрутов доступно?", "schedule", None, None, None),
        ("На каком транспорте можно доехать до стадиона?", "schedule", None, None, "Стадион"),
        ("На чем мне добраться на Пушкина?", "schedule", None, None, "Пушкина"),
        ("Как подписаться на уведомления?", "faq", None, None, None),
        ("Какая погода?", "off_topic", None, None, None),
    ],
)
def test_classify_intent_structured(
    monkeypatch: pytest.MonkeyPatch,
    text: str,
    expected_intent: str,
    expected_route: int | None,
    expected_transport: str | None,
    expected_destination: str | None,
) -> None:
    monkeypatch.setattr(
        graph_module,
        "create_opencode_model",
        lambda: _FakeIntentModel(
            graph_module.IntentClassification(
                intent=expected_intent,
                route=expected_route,
                transport=expected_transport,
                destination=expected_destination,
                confidence=0.93,
                wants_operator=False,
                dissatisfied=False,
            )
        ),
    )
    classified = graph_module.classify_intent(_state(text))

    assert graph_module.route_by_intent({**_state(text), **classified}) == expected_intent
    assert classified["route"] == expected_route
    assert classified["transport"] == expected_transport
    assert classified["destination"] == expected_destination


def test_classifier_is_called_for_off_topic(monkeypatch: pytest.MonkeyPatch) -> None:
    result = graph_module.IntentClassification(
        intent="off_topic", route=None, transport=None, confidence=1.0,
        wants_operator=False, dissatisfied=False,
    )
    monkeypatch.setattr(graph_module, "create_opencode_model", lambda: _FakeIntentModel(result))

    classified = graph_module.classify_intent(_state("Какая погода?"))

    assert classified["intent"] == "off_topic"


def test_classifier_retries_function_calling_after_json_parse_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from langchain_core.exceptions import OutputParserException

    methods: list[str] = []

    class RetryModel:
        def with_structured_output(self, schema, *, method):
            assert schema is graph_module.IntentClassification
            methods.append(method)
            return self

        def invoke(self, messages):
            if methods[-1] == "json_mode":
                raise OutputParserException("malformed JSON")
            return graph_module.IntentClassification(
                intent="schedule",
                route=3,
                transport="bus",
                destination=None,
                confidence=0.9,
                wants_operator=False,
                dissatisfied=False,
            )

    monkeypatch.setattr(graph_module, "create_opencode_model", RetryModel)

    result = graph_module.classify_intent(
        _state("выдай расписсаниукц третьего басика")
    )

    assert methods == ["json_mode", "function_calling"]
    assert result["intent"] == "schedule"
    assert result["route"] == 3
    assert result["transport"] == "bus"


def test_low_confidence_off_topic_uses_formulate_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class FakeClassifier:
        def with_structured_output(
            self,
            schema: type[graph_module.IntentClassification],
            *,
            method: str,
        ) -> "FakeClassifier":
            assert schema is graph_module.IntentClassification
            assert method == "json_mode"
            return self

        def invoke(self, messages: list) -> graph_module.IntentClassification:
            return graph_module.IntentClassification(
                intent="off_topic",
                route=None,
                transport=None,
                confidence=0.4,
                wants_operator=False,
                dissatisfied=False,
            )

    monkeypatch.setattr(graph_module, "create_opencode_model", FakeClassifier)

    result = graph_module.classify_intent(_state("Маршрутная карта?"))

    assert result["intent"] == "off_topic"
    assert result["confidence"] == 0.4


def test_schedule_reads_sqlite(monkeypatch: pytest.MonkeyPatch) -> None:
    from db import replace_schedule

    replace_schedule(3, "bus", [{"stop": "Площадь", "time": "06:20"}])
    monkeypatch.setattr(
        graph_module,
        "classify_intent",
        lambda state: {
            "intent": "schedule",
            "route": 3,
            "transport": "bus",
            "confidence": 1.0,
            "wants_operator": False,
            "dissatisfied": False,
            "classification_error": False,
        },
    )
    monkeypatch.setattr(
        graph_module,
        "formulate_answer",
        lambda state: pytest.fail("Schedule facts should not be reformulated by LLM."),
    )

    result = graph_module.build_graph().invoke(
        _state("выдай расписсаниукц третьего басика")
    )

    assert result["response"] == "Расписание автобуса №3:\nПлощадь — 06:20"


def test_schedule_without_route_lists_available_routes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict] = []
    monkeypatch.setattr(
        graph_module,
        "list_schedule_routes",
        SimpleNamespace(
            invoke=lambda arguments: calls.append(arguments)
            or "Доступны расписания: трамваи — маршруты №5."
        ),
    )

    result = graph_module.handle_schedule(
        {
            **_state("Расписание каких маршрутов доступно?"),
            "intent": "schedule",
        }
    )

    assert result["tool_result"] == "Доступны расписания: трамваи — маршруты №5."
    assert calls == [{"transport": None}]


def test_schedule_query_resolves_destination_without_route(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict] = []
    monkeypatch.setattr(
        graph_module,
        "find_routes_serving_stop",
        SimpleNamespace(
            invoke=lambda arguments: calls.append(arguments)
            or "Остановка «Стадион» есть в расписании: автобус №7."
        ),
    )

    result = graph_module.handle_schedule(
        {
            **_state("На каком транспорте можно доехать до стадиона?"),
            "intent": "schedule",
            "destination": "Стадион",
        }
    )

    assert result["tool_result"] == "Остановка «Стадион» есть в расписании: автобус №7."
    assert calls == [{"stop_name": "Стадион"}]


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
            "wants_operator": False,
            "dissatisfied": False,
            "classification_error": False,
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
            "wants_operator": True,
            "dissatisfied": False,
            "classification_error": False,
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
        assert "JSON-объект" in messages[0].content
        return self.result


def _install_formulate_result(
    monkeypatch: pytest.MonkeyPatch,
    answer: str = "Трамвай 5 стоит на проспекте Ленина из-за ДТП.",
) -> None:
    result = graph_module.FormulateResult(answer=answer)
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
        "classify_intent",
        lambda state: {
            "intent": "incident", "route": 5, "transport": "tram",
            "confidence": 1.0, "wants_operator": False,
            "dissatisfied": False, "classification_error": False,
        },
    )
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
        "classify_intent",
        lambda state: {
            "intent": "faq", "route": None, "transport": None,
            "confidence": 1.0, "wants_operator": False,
            "dissatisfied": False, "classification_error": False,
        },
    )
    monkeypatch.setattr(
        graph_module,
        "search_incidents",
        SimpleNamespace(invoke=lambda arguments: "Причины задержек указаны в базе знаний."),
    )

    result = graph_module.build_graph().invoke(_state("Какие причины задержек?"))

    assert result["escalated"] is False
    assert result["ticket_id"] is None


def test_real_escalation_dissatisfied(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        graph_module,
        "classify_intent",
        lambda state: {
            "intent": "off_topic", "route": None, "transport": None,
            "confidence": 1.0, "wants_operator": False,
            "dissatisfied": True, "classification_error": False,
        },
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
    )
    state = {
        **_state("Почему трамвай 5 стоит?"),
        "tool_result": "ДТП на Ленина.",
        "confidence": 1.0,
    }

    result = graph_module.formulate_answer(state)

    assert "оператора" in result["response"]
    assert result["escalated"] is False


def test_low_classifier_confidence_does_not_escalate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_formulate_result(monkeypatch, answer="Данных пока нет.")
    monkeypatch.setattr(
        graph_module,
        "classify_intent",
        lambda state: {
            "intent": "faq", "route": None, "transport": None,
            "confidence": 0.1, "wants_operator": False,
            "dissatisfied": False, "classification_error": False,
        },
    )
    monkeypatch.setattr(
        graph_module,
        "search_incidents",
        SimpleNamespace(invoke=lambda arguments: "Данных пока нет."),
    )
    monkeypatch.setattr(
        graph_module, "create_ticket",
        lambda *arguments: pytest.fail("Низкая уверенность не создаёт тикет."),
    )

    result = graph_module.build_graph().invoke(_state("Проверьте ситуацию с маршрутом."))

    assert result["escalated"] is False
    assert result["ticket_id"] is None


def test_classifier_failure_returns_error_without_ticket(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        graph_module, "create_opencode_model",
        lambda: (_ for _ in ()).throw(RuntimeError("offline")),
    )
    monkeypatch.setattr(
        graph_module, "create_ticket",
        lambda *arguments: pytest.fail("Ошибка классификатора не создаёт тикет."),
    )

    result = graph_module.build_graph().invoke(_state("Где трамвай 5?"))

    assert "не удалось обработать" in result["response"]
    assert result["escalated"] is False
    assert result["ticket_id"] is None


def test_neutral_complaint_question_does_not_escalate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    result = graph_module.IntentClassification(
        intent="faq",
        route=None,
        transport=None,
        confidence=1.0,
        wants_operator=False,
        dissatisfied=False,
    )
    monkeypatch.setattr(
        graph_module, "create_opencode_model", lambda: _FakeIntentModel(result)
    )

    classified = graph_module.classify_intent(
        _state("Как подать жалобу на маршрут?")
    )

    assert graph_module.route_by_intent({**_state("Как подать жалобу?"), **classified}) == "faq"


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
