"""Smoke-тесты набора и инфраструктуры оценки."""

import json
from pathlib import Path
from typing import Any

import pytest

import judge
import run_eval
from judge import JudgeScore

GOLDEN_SET_PATH = Path(__file__).resolve().parent / "golden_set.json"
ADMIN_GOLDEN_SET_PATH = Path(__file__).resolve().parent / "admin_golden_set.json"
_REQUIRED_FIELDS = {
    "id",
    "question",
    "intent",
    "expected_route",
    "expected_transport",
    "expected_facts",
    "should_escalate",
    "notes",
}


def test_golden_set_valid() -> None:
    questions = json.loads(GOLDEN_SET_PATH.read_text(encoding="utf-8"))
    assert len(questions) >= 25
    assert len({question["id"] for question in questions}) == len(questions)
    for question in questions:
        assert _REQUIRED_FIELDS <= question.keys()
        assert question["intent"] in {
            "incident",
            "schedule",
            "faq",
            "off_topic",
            "subscribe",
            "unsubscribe",
            "show_subscriptions",
            "show_journeys",
            "remove_journeys",
            "user_report",
            "show_report_status",
        }
        assert isinstance(question["expected_facts"], list)
        assert all(isinstance(fact, str) and fact for fact in question["expected_facts"])
        assert isinstance(question["should_escalate"], bool)


def test_admin_golden_set_valid() -> None:
    tasks = json.loads(ADMIN_GOLDEN_SET_PATH.read_text(encoding="utf-8"))
    assert len(tasks) >= 15
    assert len({task["id"] for task in tasks}) == len(tasks)
    for task in tasks:
        assert task["kind"] in {
            "event_parser",
            "proposal_extract",
            "proposal_fields",
            "review",
            "summarize",
        }
        assert "notes" in task
        if "expect_raises" in task:
            assert task["expect_raises"] in {"SuspiciousInput", "ValueError", "ParserUnavailable"}
        else:
            assert isinstance(task.get("expected", {}), dict)
            assert isinstance(task.get("expected_facts", []), list)


def test_admin_check_fields_facts_and_errors() -> None:
    import benchmark

    task = {
        "expected": {"routes": [["bus", 22], ["bus", 31]], "street": "Чистопольская"},
        "expected_facts": ["дтп"],
    }
    result = {
        "routes": [{"transport": "bus", "route": 31}, {"transport": "bus", "route": 22}],
        "street": "Чистопольская",
        "reason": "ДТП",
    }
    success, accuracy = benchmark._admin_check(task, result, None)
    assert success is True
    assert accuracy == 1.0

    success, accuracy = benchmark._admin_check(task, {"routes": [], "street": None}, None)
    assert success is False
    assert accuracy < 1.0

    raises_task = {"expect_raises": "SuspiciousInput"}
    assert benchmark._admin_check(raises_task, None, "SuspiciousInput") == (True, 1.0)
    assert benchmark._admin_check(raises_task, None, "ValueError") == (False, 0.0)

    case_task = {"expected": {"street": "Чистопольская"}}
    assert benchmark._admin_check(case_task, {"street": "чистопольская"}, None) == (True, 1.0)

    report_task = {"min_len": {"report": 5}}
    assert benchmark._admin_check(report_task, "Сводка", None) == (True, 1.0)
    assert benchmark._admin_check(report_task, "Ок", None) == (False, 0.0)


def test_judge_returns_score(monkeypatch: pytest.MonkeyPatch) -> None:
    expected_score = JudgeScore(
        relevance=0.9,
        factuality=1.0,
        tone=0.8,
        reasoning="Ответ соответствует вопросу и содержит ожидаемые факты.",
    )

    class FakeModel:
        def with_structured_output(self, schema: type[JudgeScore]) -> "FakeModel":
            assert schema is JudgeScore
            return self

        def invoke(self, messages: list[Any]) -> JudgeScore:
            return expected_score

    monkeypatch.setattr(judge, "create_opencode_model", lambda: FakeModel())
    scored = judge.judge_answer(
        "Почему трамвай 5 стоит?",
        "ДТП на Ленина, трамвай стоит.",
        {"intent": "incident", "expected_facts": ["ДТП", "Ленина", "трамвай"]},
    )

    assert scored == {
        "relevance": 0.9,
        "factuality": 1.0,
        "tone": 0.8,
        "overall": 0.9,
        "reasoning": expected_score.reasoning,
    }


def test_runner_limit(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(
        run_eval.core,
        "ask",
        lambda user_id, platform, text: type(
            "Response",
            (),
            {"text": "Расписание временно недоступно.", "escalated": False, "ticket_id": None},
        )(),
    )
    monkeypatch.setattr(
        run_eval,
        "classify_intent",
        lambda state: {
            "intent": "schedule",
            "route": None,
            "transport": None,
            "confidence": 1.0,
        },
    )
    monkeypatch.setattr(
        run_eval,
        "judge_answer",
        lambda question, answer, expected: {
            "relevance": 1.0,
            "factuality": 1.0,
            "tone": 1.0,
            "overall": 1.0,
            "reasoning": "Тестовая оценка.",
        },
    )

    result = run_eval.run_evaluation(
        limit=1, no_judge=True, output_dir=tmp_path
    )

    assert result["summary"]["questions"] == 1
    assert result["results"][0]["id"] == "q001"
    assert result["json_path"].is_file()
    assert result["csv_path"].is_file()
