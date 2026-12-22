from types import SimpleNamespace
from datetime import date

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
        "user_dissatisfied": False,
        "wants_operator": False,
        "trips": [],
        "incident_found": False,
        "subscription_action": None,
        "destination_stop": None,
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


def _install_classifier(
    monkeypatch: pytest.MonkeyPatch,
    result: graph_module.IntentClassification,
    expected_context: str | None = None,
) -> None:
    class FakeClassifier:
        def with_structured_output(self, schema):
            assert schema is graph_module.IntentClassification
            return self

        def invoke(self, messages):
            assert "Сегодня " in messages[0].content
            if expected_context:
                assert expected_context in messages[0].content
            return result

    monkeypatch.setattr(graph_module, "create_opencode_model", FakeClassifier)


def test_classify_intent_uses_structured_llm_for_slang(monkeypatch: pytest.MonkeyPatch) -> None:
    trips = [
        graph_module.Trip(route=3, transport="bus", days=list(range(7))),
        graph_module.Trip(route=5, transport="tram", days=[4]),
    ]
    _install_classifier(
        monkeypatch,
        graph_module.IntentClassification(
            intent="subscribe", confidence=0.93, trips=trips
        ),
    )

    result = graph_module.classify_intent(
        _state("дарова, каждый день на третьем басике и по пт на пятом трамвауцар")
    )

    assert result["intent"] == "subscribe"
    assert result["trips"] == [trip.model_dump() for trip in trips]
    assert graph_module.route_by_intent({**_state("текст"), **result}) == "subscribe"


def test_slang_subscription_flows_from_classification_to_database(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import db

    db.replace_schedule(3, "bus", [{"stop": "A", "time": "06:00"}])
    db.replace_schedule(5, "tram", [{"stop": "B", "time": "07:00"}])
    _install_classifier(
        monkeypatch,
        graph_module.IntentClassification(
            intent="subscribe",
            confidence=0.93,
            trips=[
                graph_module.Trip(route=3, transport="bus", days=list(range(7))),
                graph_module.Trip(route=5, transport="tram", days=[4]),
            ],
        ),
    )

    result = graph_module.build_graph().invoke(
        _state("дарова кароче каждый день на третьем басике и по пт на 5 трамвауцар")
    )

    assert "Автобус №3: каждый день" in result["response"]
    assert "Трамвай №5: пт" in result["response"]
    assert {
        (item.route, item.transport, item.days_mask)
        for item in db.list_subscriptions("user-1", "telegram")
    } == {(3, "bus", 127), (5, "tram", 1 << 4)}


def test_off_topic_is_also_classified_by_llm(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_classifier(
        monkeypatch,
        graph_module.IntentClassification(intent="off_topic", confidence=0.9),
    )
    result = graph_module.classify_intent(_state("Какая погода?"))
    assert result["intent"] == "off_topic"


def test_neutral_complaint_question_is_not_escalated(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_classifier(
        monkeypatch,
        graph_module.IntentClassification(
            intent="faq", confidence=0.8, dissatisfied=False,
        ),
    )
    result = graph_module.classify_intent(_state("Как подать жалобу на перевозчика?"))
    assert result["user_dissatisfied"] is False
    assert graph_module.route_by_intent({**_state("текст"), **result}) == "faq"


def test_general_delay_causes_are_faq(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_classifier(
        monkeypatch,
        graph_module.IntentClassification(intent="faq", confidence=0.9),
    )
    result = graph_module.classify_intent(_state("Из-за чего обычно бывают задержки?"))
    assert result["intent"] == "faq"


def test_low_confidence_off_topic_uses_formulate_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class FakeClassifier:
        def with_structured_output(
            self,
            schema: type[graph_module.IntentClassification],
        ) -> "FakeClassifier":
            assert schema is graph_module.IntentClassification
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
            "user_dissatisfied": False,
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


def test_stop_time_lookup_runs_after_classification(monkeypatch: pytest.MonkeyPatch) -> None:
    from db import replace_schedule

    replace_schedule(10, "bus", [{"stop": "Больница", "time": "06:40"}])
    classified = []

    def classify(state):
        classified.append(True)
        return {
            "intent": "schedule", "route": None, "transport": "bus",
            "confidence": 1.0, "wants_operator": False,
            "user_dissatisfied": False, "trips": [],
        }

    monkeypatch.setattr(graph_module, "classify_intent", classify)
    monkeypatch.setattr(
        graph_module,
        "formulate_answer",
        lambda state: pytest.fail("Exact stop lookup already produced the response"),
    )
    graph = graph_module.build_graph()

    found = graph.invoke(_state("Какой автобус приедет на остановку Больница в 06:40?"))
    missing = graph.invoke(_state("Какой автобус приедет на остановку Больница в 06:41?"))

    assert "Автобус №10" in found["response"] and "06:40" in found["response"]
    assert "нет подходящих рейсов" in missing["response"]
    assert classified == [True, True]


def test_subscribe_saves_and_replaces_days_and_dates(monkeypatch: pytest.MonkeyPatch) -> None:
    import db

    monkeypatch.setattr(graph_module, "_today", lambda: date(2026, 12, 14))
    db.replace_schedule(3, "bus", [{"stop": "A", "time": "06:00"}])
    db.replace_schedule(5, "tram", [{"stop": "B", "time": "07:00"}])
    db.replace_schedule(10, "trolleybus", [{"stop": "C", "time": "08:00"}])
    state = {
        **_state("регулярно езжу"),
        "trips": [
            {"route": 3, "transport": "bus", "days": list(range(7)), "dates": []},
            {"route": 5, "transport": "tram", "days": [4], "dates": []},
            {
                "route": 10,
                "transport": "trolleybus",
                "days": [],
                "dates": ["2026-12-13", "2026-12-15"],
            },
        ],
    }

    reply = graph_module.handle_subscribe(state)["response"]
    subscriptions = db.list_subscriptions("user-1", "telegram")
    assert "Автобус №3: каждый день" in reply
    assert "Трамвай №5: пт" in reply
    assert "Троллейбус №10: 15.12.2026" in reply
    assert {item.route: (item.days_mask, item.dates) for item in subscriptions} == {
        3: (127, []), 5: (1 << 4, []), 10: (0, ["2026-12-15"]),
    }

    state["trips"] = [{"route": 3, "transport": "bus", "days": [1, 3], "dates": []}]
    graph_module.handle_subscribe(state)
    updated, = [item for item in db.list_subscriptions("user-1", "telegram") if item.route == 3]
    assert updated.days_mask == (1 << 1) | (1 << 3)


def test_subscribe_rejects_unknown_route_and_requests_missing_details() -> None:
    unknown = {
        **_state("еду на неизвестном"),
        "trips": [{"route": 99, "transport": "tram", "days": [4], "dates": []}],
    }
    assert "такого маршрута нет" in graph_module.handle_subscribe(unknown)["response"]

    missing = {**_state("езжу регулярно"), "trips": [{"route": None, "transport": None}]}
    assert "Напиши одним сообщением" in graph_module.handle_subscribe(missing)["response"]


def test_unsubscribe_all_only_removes_calling_passengers_subscriptions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import db

    db.add_subscription("user-1", "telegram", 3, "bus")
    db.add_subscription("user-1", "telegram", 5, "tram")
    db.add_subscription("other", "telegram", 3, "bus")
    _install_classifier(
        monkeypatch,
        graph_module.IntentClassification(
            intent="unsubscribe", confidence=0.95,
            subscription_action="remove_all",
        ),
    )

    result = graph_module.build_graph().invoke(_state("Убери все подписки"))

    assert "Удалил все подписки (2)" in result["response"]
    assert db.list_subscriptions("user-1", "telegram") == []
    assert len(db.list_subscriptions("other", "telegram")) == 1


def test_unsubscribe_selected_route_keeps_other_subscriptions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import db

    db.add_subscription("user-1", "vk", 3, "bus")
    db.add_subscription("user-1", "vk", 5, "tram", days_mask=16)
    _install_classifier(
        monkeypatch,
        graph_module.IntentClassification(
            intent="unsubscribe", confidence=0.92,
            subscription_action="remove_selected",
            trips=[graph_module.Trip(route=3, transport="bus")],
        ),
    )

    result = graph_module.build_graph().invoke(
        {**_state("Убери автобус 3"), "platform": "vk"}
    )

    assert "Автобус №3" in result["response"]
    remaining, = db.list_subscriptions("user-1", "vk")
    assert (remaining.route, remaining.transport, remaining.days_mask) == (5, "tram", 16)


def test_changed_routine_reconciles_using_existing_subscription_context(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import db

    db.replace_schedule(3, "bus", [{"stop": "A", "time": "06:00"}])
    db.replace_schedule(5, "tram", [{"stop": "B", "time": "07:00"}])
    db.add_subscription("user-1", "vk", 3, "bus")
    db.add_subscription("user-1", "vk", 5, "tram", days_mask=16)
    _install_classifier(
        monkeypatch,
        graph_module.IntentClassification(
            intent="subscribe", confidence=0.9,
            subscription_action="replace_all",
            trips=[graph_module.Trip(route=5, transport="tram", days=[4])],
        ),
        expected_context="Автобус №3: каждый день",
    )

    result = graph_module.build_graph().invoke(
        {**_state("Меня уволили, теперь только в зал по пятницам, скорректируй подписки"),
         "platform": "vk"}
    )

    assert "Подписки скорректированы" in result["response"]
    subscriptions, = db.list_subscriptions("user-1", "vk")
    assert (subscriptions.route, subscriptions.transport, subscriptions.days_mask) == (
        5, "tram", 1 << 4
    )


def test_failed_full_subscription_replacement_keeps_old_rows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import db

    db.add_subscription("user-1", "telegram", 3, "bus")
    _install_classifier(
        monkeypatch,
        graph_module.IntentClassification(
            intent="subscribe", confidence=0.9,
            subscription_action="replace_all",
            trips=[graph_module.Trip(route=99, transport="tram", days=[4])],
        ),
    )
    result = graph_module.build_graph().invoke(
        _state("Скорректируй подписки, оставь трамвай 99 по пятницам")
    )
    assert "Подписки не изменены" in result["response"]
    assert [(item.route, item.transport) for item in db.list_subscriptions("user-1", "telegram")] == [
        (3, "bus")
    ]


def test_empty_full_replacement_keeps_old_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    import db

    db.add_subscription("user-1", "telegram", 3, "bus")
    _install_classifier(
        monkeypatch,
        graph_module.IntentClassification(
            intent="subscribe", confidence=0.5,
            subscription_action="replace_all", trips=[],
        ),
    )

    result = graph_module.build_graph().invoke(
        _state("Скорректируй мои подписки согласно новому расписанию")
    )

    assert "Подписки не изменены" in result["response"]
    old, = db.list_subscriptions("user-1", "telegram")
    assert old.route == 3 and old.days_mask == 127


def test_available_schedule_routes_are_returned_from_sqlite(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import db

    db.replace_schedule(3, "bus", [{"stop": "A", "time": "06:00"}])
    db.replace_schedule(10, "bus", [{"stop": "B", "time": "07:00"}])
    db.replace_schedule(5, "tram", [{"stop": "C", "time": "08:00"}])
    monkeypatch.setattr(
        graph_module,
        "classify_intent",
        lambda state: {
            "intent": "schedule", "route": None, "transport": None,
            "confidence": 0.9, "wants_operator": False,
            "user_dissatisfied": False, "trips": [],
            "subscription_action": None,
        },
    )

    result = graph_module.build_graph().invoke(_state("Какие маршруты доступны для подписки?"))

    assert "Автобус: 3, 10" in result["response"]
    assert "Трамвай: 5" in result["response"]


def test_show_my_subscriptions_returns_database_rows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import db

    db.add_subscription("user-1", "vk", 3, "bus", days_mask=10)
    _install_classifier(
        monkeypatch,
        graph_module.IntentClassification(
            intent="show_subscriptions", confidence=0.95,
        ),
    )

    result = graph_module.build_graph().invoke(
        {**_state("покажи мои подписки"), "platform": "vk"}
    )

    assert "Твои подписки" in result["response"]
    assert "Автобус №3: вт, чт" in result["response"]


def test_show_my_subscriptions_handles_empty_list(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_classifier(
        monkeypatch,
        graph_module.IntentClassification(
            intent="show_subscriptions", confidence=0.95,
        ),
    )
    result = graph_module.build_graph().invoke(_state("покажи мои подписки"))
    assert result["response"] == "У тебя пока нет подписок."


def test_destination_stop_finds_routes_even_with_typo_in_transport(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import db

    db.replace_schedule(3, "bus", [{"stop": "Мост", "time": "06:20"}])
    db.replace_schedule(10, "bus", [{"stop": "Площадь", "time": "06:25"}])
    _install_classifier(
        monkeypatch,
        graph_module.IntentClassification(
            intent="schedule", route=None, transport="bus", confidence=0.9,
            destination_stop="Мост",
        ),
    )

    result = graph_module.build_graph().invoke(
        _state("на каком абобусе мне доезать можно до моста")
    )

    assert "Автобус №3" in result["response"]
    assert "Автобус №10" not in result["response"]
    assert "Мост" in result["response"]


def test_schedule_route_with_transfer(monkeypatch: pytest.MonkeyPatch) -> None:
    import db

    db.replace_schedule(74, "bus", [
        {"stop": 'СК "Олимп"', "time": "14:09"},
        {"stop": "Старо-Татарская слобода", "time": "14:32"},
    ], start_time="14:09")
    db.replace_schedule(10, "bus", [
        {"stop": "Старо-Татарская слобода", "time": "14:40"},
        {"stop": 'Станция метро "Площадь Г.Тукая"', "time": "14:55"},
    ], start_time="14:40")
    _install_classifier(
        monkeypatch,
        graph_module.IntentClassification(
            intent="schedule", confidence=0.9,
            origin_stop="СК Олимп", destination_stop='Станция метро "Площадь Г.Тукая"',
        ),
    )
    result = graph_module.build_graph().invoke(
        _state("как от ск олимп доехать до площади тукая")
    )
    assert "с пересадкой" in result["response"]
    assert "Автобус №74 → Автобус №10" in result["response"]
    assert "Старо-Татарская слобода" in result["response"]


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
            "user_dissatisfied": False,
            "trips": [],
        },
    )
    monkeypatch.setattr(
        graph_module,
        "db_get_active_incidents",
        lambda route, transport: [],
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


def test_incident_phrase_does_not_create_subscription(monkeypatch: pytest.MonkeyPatch) -> None:
    import db

    monkeypatch.setattr(
        graph_module,
        "classify_intent",
        lambda state: {
            "intent": "incident", "route": 5, "transport": "tram",
            "confidence": 1.0, "wants_operator": False,
            "user_dissatisfied": False, "trips": [],
        },
    )
    monkeypatch.setattr(graph_module, "db_get_active_incidents", lambda *_: [])
    monkeypatch.setattr(
        graph_module, "search_incidents",
        SimpleNamespace(invoke=lambda arguments: "Нет данных"),
    )
    monkeypatch.setattr(
        graph_module,
        "formulate_answer",
        lambda state: {"response": "Нет активной задержки.", "escalated": False},
    )

    result = graph_module.build_graph().invoke(_state("почему пятерка трамвай стоит??"))

    assert "Нет активной задержки" in result["response"]
    assert db.list_subscriptions("user-1", "telegram") == []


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
            "user_dissatisfied": False,
            "trips": [],
        },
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
        method: str | None = None,
    ) -> "_FakeStructuredModel":
        assert schema is graph_module.FormulateResult
        assert method in (None, "json_mode")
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
            "user_dissatisfied": False, "trips": [],
        },
    )
    monkeypatch.setattr(
        graph_module,
        "db_get_active_incidents",
        lambda route, transport: [SimpleNamespace(
            route=5, transport="tram", reason="ДТП на проспекте Ленина"
        )],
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
            "user_dissatisfied": False, "trips": [],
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


def test_real_escalation_requires_operator_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_classifier(
        monkeypatch,
        graph_module.IntentClassification(
            intent="faq", confidence=0.2, wants_operator=True,
        ),
    )
    monkeypatch.setattr(graph_module, "create_ticket", lambda *arguments: 42)

    result = graph_module.build_graph().invoke(_state("вы задолбали, дайте человека"))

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
    _install_formulate_result(monkeypatch)
    state = {
        **_state("Проверьте ситуацию с маршрутом."),
        "tool_result": "ДТП на Ленина.",
        "confidence": 0.49,
    }

    monkeypatch.setattr(
        graph_module, "classify_intent", lambda _: {
            "intent": "incident", "confidence": state["confidence"], "route": 5,
            "transport": "tram", "wants_operator": False, "user_dissatisfied": False,
        },
    )
    monkeypatch.setattr(graph_module, "db_get_active_incidents", lambda *_: [
        SimpleNamespace(route=5, transport="tram", reason=state["tool_result"]),
    ])
    result = graph_module.build_graph().invoke(_state("Проверьте ситуацию с маршрутом."))

    assert result["escalated"] is False
    assert "ДТП" in result["response"]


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


def test_show_journeys_returns_saved_journeys_not_subscriptions(monkeypatch):
    import db
    from journeys import reply_to_command

    db.replace_schedule(1, "trolleybus", [
        {"stop": "СК Олимп", "time": "14:07"}, {"stop": "Улица Четаева", "time": "14:16"},
    ], start_time="14:07")
    assert "сохранена" in reply_to_command(
        "user-1", "telegram", "/trip троллейбус 1 | СК Олимп | Улица Четаева | 14:07"
    )
    db.add_subscription("user-1", "telegram", 2, "trolleybus")
    _install_classifier(
        monkeypatch,
        graph_module.IntentClassification(intent="show_journeys", confidence=0.95),
    )
    result = graph_module.build_graph().invoke(_state("мои поездки"))
    assert "СК Олимп → Улица Четаева" in result["response"]
    assert "Троллейбус №2" not in result["response"]


def test_remove_journey_asks_clarification_and_removes_by_criteria(monkeypatch):
    import db
    from journeys import list_journeys, reply_to_command

    db.replace_schedule(1, "trolleybus", [
        {"stop": "СК Олимп", "time": "06:07"}, {"stop": "Улица Четаева", "time": "06:16"},
    ], start_time="06:07")
    db.replace_schedule(1, "trolleybus", [
        {"stop": "СК Олимп", "time": "14:07"}, {"stop": "Улица Четаева", "time": "14:16"},
    ], start_time="14:07")
    for departure in ("06:07", "14:07"):
        assert "сохранена" in reply_to_command(
            "user-1", "telegram", f"/trip троллейбус 1 | СК Олимп | Улица Четаева | {departure}"
        )
    _install_classifier(
        monkeypatch,
        graph_module.IntentClassification(
            intent="remove_journeys", confidence=0.92,
            journey_action="remove_one",
            journey_filter=graph_module.JourneyFilter(route=1, transport="trolleybus"),
        ),
    )
    ambiguous = graph_module.build_graph().invoke(_state("удали поездку на 1 троллейбусе"))
    assert "уточни" in ambiguous["response"].lower()
    assert "06:07" in ambiguous["response"] and "14:07" in ambiguous["response"]
    assert len(list_journeys("user-1", "telegram")) == 2

    _install_classifier(
        monkeypatch,
        graph_module.IntentClassification(
            intent="remove_journeys", confidence=0.92,
            journey_action="remove_one",
            journey_filter=graph_module.JourneyFilter(time_from="00:00", time_to="12:00"),
        ),
    )
    removed = graph_module.build_graph().invoke(_state("удали утреннюю поездку"))
    assert "Удалил поездку" in removed["response"]
    remain = list_journeys("user-1", "telegram")
    assert [row["departure"] for row in remain] == ["14:07"]

    _install_classifier(
        monkeypatch,
        graph_module.IntentClassification(
            intent="remove_journeys", confidence=0.92,
            journey_action="remove_matching",
            journey_filter=graph_module.JourneyFilter(stop="Улица Четаева"),
        ),
    )
    matched = graph_module.build_graph().invoke(_state("удали все поездки через Четаева"))
    assert "Удалил поездку" in matched["response"]
    assert list_journeys("user-1", "telegram") == []


def test_remove_all_journeys_only_for_current_user(monkeypatch):
    import db
    from journeys import list_journeys, reply_to_command

    db.replace_schedule(1, "trolleybus", [
        {"stop": "СК Олимп", "time": "14:07"}, {"stop": "Улица Четаева", "time": "14:16"},
    ], start_time="14:07")
    for user in ("user-1", "user-2"):
        assert "сохранена" in reply_to_command(
            user, "telegram", "/trip троллейбус 1 | СК Олимп | Улица Четаева | 14:07"
        )
    _install_classifier(
        monkeypatch,
        graph_module.IntentClassification(
            intent="remove_journeys", confidence=0.95, journey_action="remove_all"
        ),
    )
    result = graph_module.build_graph().invoke(_state("удали все поездки"))
    assert "Удалил все поездки (1)" in result["response"]
    assert list_journeys("user-1", "telegram") == []
    assert len(list_journeys("user-2", "telegram")) == 1


def test_two_path_trips_same_route_keep_subscription_window(monkeypatch):
    import db
    from journeys import list_journeys

    for departure, arrival in (("14:07", "14:16"), ("20:07", "20:16")):
        db.replace_schedule(1, "trolleybus", [
            {"stop": "СК Олимп", "time": departure},
            {"stop": "Улица Четаева", "time": arrival},
        ], start_time=departure)
    for time_from, time_to in (("13:00", "16:00"), ("19:00", "21:00")):
        _install_classifier(
            monkeypatch,
            graph_module.IntentClassification(
                intent="subscribe", confidence=0.9,
                trips=[graph_module.Trip(
                    route=1, transport="trolleybus", days=list(range(7)),
                    origin="СК Олимп", destination="Улица Четаева",
                    time_from=time_from, time_to=time_to,
                )],
            ),
        )
        result = graph_module.build_graph().invoke(_state(
            "каждый день езжу на троллейбусе 1 от СК Олимп до Четаева"
        ))
        assert "Троллейбус №1" in result["response"]
    journeys = list_journeys("user-1", "telegram")
    assert sorted(row["departure"] for row in journeys) == ["14:07", "20:07"]
    subscription, = db.list_subscriptions("user-1", "telegram")
    assert (subscription.time_from, subscription.time_to) == ("13:37", "20:46")


def test_remove_journey_updates_subscription_window(monkeypatch):
    import db
    from journeys import list_journeys, reply_to_command

    for departure, arrival in (("06:07", "06:16"), ("14:07", "14:16")):
        db.replace_schedule(1, "trolleybus", [
            {"stop": "СК Олимп", "time": departure},
            {"stop": "Улица Четаева", "time": arrival},
        ], start_time=departure)
    for time_from, time_to in (("05:00", "07:00"), ("13:00", "16:00")):
        _install_classifier(
            monkeypatch,
            graph_module.IntentClassification(
                intent="subscribe", confidence=0.9,
                trips=[graph_module.Trip(
                    route=1, transport="trolleybus", days=list(range(7)),
                    origin="СК Олимп", destination="Улица Четаева",
                    time_from=time_from, time_to=time_to,
                )],
            ),
        )
        graph_module.build_graph().invoke(_state("каждый день езжу на троллейбусе 1"))
    subscription, = db.list_subscriptions("user-1", "telegram")
    assert (subscription.time_from, subscription.time_to) == ("05:37", "14:46")

    _install_classifier(
        monkeypatch,
        graph_module.IntentClassification(
            intent="remove_journeys", confidence=0.9, journey_action="remove_one",
            journey_filter=graph_module.JourneyFilter(time_from="00:00", time_to="12:00"),
        ),
    )
    removed = graph_module.build_graph().invoke(_state("удали утреннюю поездку"))
    assert "Удалил поездку" in removed["response"]
    assert [row["departure"] for row in list_journeys("user-1", "telegram")] == ["14:07"]
    subscription, = db.list_subscriptions("user-1", "telegram")
    assert (subscription.time_from, subscription.time_to) == ("13:37", "14:46")

    assert "не найдена" in reply_to_command("user-1", "telegram", "/trip_remove 999999")
    remaining = list_journeys("user-1", "telegram")
    assert "Поездка удалена" in reply_to_command(
        "user-1", "telegram", f"/trip_remove {remaining[0]['id']}"
    )
    subscription, = db.list_subscriptions("user-1", "telegram")
    assert (subscription.time_from, subscription.time_to) == (None, None)


def test_plain_path_message_saves_journey_and_subscription(monkeypatch):
    import db
    from journeys import reply_to_command

    db.replace_schedule(1, "trolleybus", [
        {"stop": "СК Олимп", "time": "14:07"}, {"stop": "Улица Четаева", "time": "14:16"},
    ], start_time="14:07")
    _install_classifier(
        monkeypatch,
        graph_module.IntentClassification(
            intent="subscribe", confidence=0.9,
            trips=[graph_module.Trip(
                route=1, transport="trolleybus", days=list(range(7)),
                origin="СК Олимп", destination="Улица Четаева",
                time_from="13:00", time_to="16:00",
            )],
        ),
    )
    result = graph_module.build_graph().invoke(
        _state("каждый день езжу на троллейбусе 1 от СК Олимп до Улицы Четаева с 13 до 16")
    )
    assert "Троллейбус №1: 14:07 СК Олимп → 14:16 Улица Четаева" in result["response"]
    assert "поездки и подписки" in result["response"]
    sub, = db.list_subscriptions("user-1", "telegram")
    assert (sub.route, sub.transport, sub.days_mask, sub.time_from, sub.time_to) == (
        1, "trolleybus", 127, "13:37", "14:46"
    )
    assert "СК Олимп → Улица Четаева" in reply_to_command("user-1", "telegram", "/trips")


def test_all_day_path_saves_all_trips_and_full_day_subscription(monkeypatch):
    import db
    from journeys import list_journeys

    for departure, arrival in (("06:07", "06:16"), ("14:07", "14:16"), ("20:07", "20:16")):
        db.replace_schedule(1, "trolleybus", [
            {"stop": "СК Олимп", "time": departure},
            {"stop": "Улица Четаева", "time": arrival},
        ], start_time=departure)
    _install_classifier(
        monkeypatch,
        graph_module.IntentClassification(
            intent="subscribe", confidence=0.9,
            trips=[graph_module.Trip(
                route=1, transport="trolleybus", days=[1],
                origin="СК Олимп", destination="Улица Четаева",
            )],
        ),
    )
    result = graph_module.build_graph().invoke(_state(
        "по вторникам езжу на троллейбусе 1 от СК Олимп до Улицы Четаева весь день"
    ))
    assert all(departure in result["response"] for departure in ("06:07", "14:07", "20:07"))
    journeys = list_journeys("user-1", "telegram")
    assert sorted(row["departure"] for row in journeys) == ["06:07", "14:07", "20:07"]
    sub, = db.list_subscriptions("user-1", "telegram")
    assert (sub.route, sub.transport, sub.days_mask) == (1, "trolleybus", 1 << 1)
    assert (sub.time_from, sub.time_to) == (None, None)
