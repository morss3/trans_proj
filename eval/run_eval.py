"""Запуск эталонной оценки качества транспортного агента."""

import argparse
import csv
import json
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import core
from graph import classify_intent
from judge import judge_answer

EVAL_DIR = Path(__file__).resolve().parent
GOLDEN_SET_PATH = EVAL_DIR / "golden_set.json"
_REFUSAL_MARKERS = (
    "нет данных",
    "данных нет",
    "нет информации",
    "активных задержек нет",
    "временно недоступно",
    "не могу помочь",
    "не располагаю",
)


def _initial_state(question: str) -> dict[str, Any]:
    """Создаёт минимальное состояние для классификационного узла графа."""
    return {
        "messages": [("user", question)],
        "user_id": "eval_user",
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
    }


def _average(values: list[float]) -> float | None:
    """Возвращает среднее значение или None для пустого списка."""
    return round(sum(values) / len(values), 2) if values else None


def _build_summary(results: list[dict[str, Any]]) -> dict[str, Any]:
    """Собирает агрегированные метрики по вопросам."""
    count = len(results)
    escalated_count = sum(bool(result["escalated"]) for result in results)
    refusal_count = sum(bool(result["honest_refusal"]) for result in results)
    intent_correct = sum(bool(result["intent_correct"]) for result in results)
    score_names = ("relevance", "factuality", "tone", "overall")
    return {
        "questions": count,
        **{
            f"avg_{name}": _average(
                [
                    float(result[name])
                    for result in results
                    if result[name] is not None
                ]
            )
            for name in score_names
        },
        "escalated_count": escalated_count,
        "escalation_rate": round(escalated_count / count, 4) if count else 0.0,
        "avg_latency_seconds": _average(
            [float(result["latency_seconds"]) for result in results]
        ),
        "honest_refusal_count": refusal_count,
        "honest_refusal_rate": round(refusal_count / count, 4) if count else 0.0,
        "intent_correct": intent_correct,
        "intent_accuracy": round(intent_correct / count, 4) if count else 0.0,
    }


def _write_results(
    results: list[dict[str, Any]],
    summary: dict[str, Any],
    output_dir: Path,
) -> tuple[Path, Path]:
    """Сохраняет полный результат в JSON и CSV."""
    output_dir.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    json_path = output_dir / f"results_{timestamp}.json"
    csv_path = output_dir / f"results_{timestamp}.csv"
    payload = {"created_at": timestamp, "summary": summary, "results": results}
    json_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    columns = [
        "id",
        "question",
        "intent",
        "actual_intent",
        "intent_correct",
        "answer",
        "relevance",
        "factuality",
        "tone",
        "overall",
        "latency_seconds",
        "escalated",
        "should_escalate",
        "honest_refusal",
        "reasoning",
    ]
    with csv_path.open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(results)
    return json_path, csv_path


def _print_summary(summary: dict[str, Any]) -> None:
    """Печатает сводные метрики оценки."""
    print("=== EVAL RESULTS ===")
    print(f"Questions: {summary['questions']}")
    for metric in ("relevance", "factuality", "tone", "overall"):
        value = summary[f"avg_{metric}"]
        print(f"Avg {metric}: {'N/A' if value is None else f'{value:.2f}'}")
    total = summary["questions"]
    escalated = summary["escalated_count"]
    print(
        f"Escalation rate: {summary['escalation_rate']:.1%} "
        f"({escalated}/{total})"
    )
    latency = summary["avg_latency_seconds"]
    print(f"Avg latency: {'N/A' if latency is None else f'{latency:.2f}s'}")
    refusals = summary["honest_refusal_count"]
    print(
        f"Honest refusal rate: {summary['honest_refusal_rate']:.1%} "
        f"({refusals}/{total})"
    )
    correct = summary["intent_correct"]
    print(
        f"Intent accuracy: {summary['intent_accuracy']:.1%} "
        f"({correct}/{total})"
    )


def run_evaluation(
    limit: int | None = None,
    no_judge: bool = False,
    output_dir: Path = EVAL_DIR,
) -> dict[str, Any]:
    """Прогоняет golden set, оценивает ответы и сохраняет результаты."""
    questions = json.loads(GOLDEN_SET_PATH.read_text(encoding="utf-8"))
    if limit is not None:
        if limit < 1:
            raise ValueError("--limit должен быть не меньше 1.")
        questions = questions[:limit]
    results: list[dict[str, Any]] = []

    for expected in questions:
        question = expected["question"]
        started = time.perf_counter()
        response = core.ask(
            user_id="eval_user", platform="telegram", text=question
        )
        latency = time.perf_counter() - started
        classified = classify_intent(_initial_state(question))
        actual_intent = classified["intent"]
        answer = response.text
        refusal = any(marker in answer.casefold() for marker in _REFUSAL_MARKERS)
        judge_scores: dict[str, Any] = {
            "relevance": None,
            "factuality": None,
            "tone": None,
            "overall": None,
            "reasoning": "",
        }
        if not no_judge:
            judge_scores = judge_answer(question, answer, expected)

        results.append(
            {
                "id": expected["id"],
                "question": question,
                "intent": expected["intent"],
                "actual_intent": actual_intent,
                "intent_correct": actual_intent == expected["intent"],
                "expected_route": expected["expected_route"],
                "expected_transport": expected["expected_transport"],
                "expected_facts": expected["expected_facts"],
                "should_escalate": expected["should_escalate"],
                "answer": answer,
                "latency_seconds": round(latency, 3),
                "escalated": response.escalated,
                "ticket_id": response.ticket_id,
                "honest_refusal": refusal,
                **judge_scores,
            }
        )
        print(
            f"[{expected['id']}] intent={actual_intent} "
            f"latency={latency:.2f}s escalated={response.escalated}"
        )

    summary = _build_summary(results)
    json_path, csv_path = _write_results(results, summary, output_dir)
    _print_summary(summary)
    print(f"JSON: {json_path}")
    print(f"CSV: {csv_path}")
    return {"summary": summary, "results": results, "json_path": json_path, "csv_path": csv_path}


def main(argv: list[str] | None = None) -> int:
    """Разбирает параметры командной строки и запускает оценку."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, help="Оценить только первые N вопросов")
    parser.add_argument(
        "--no-judge",
        action="store_true",
        help="Пропустить LLM-as-judge, оставив latency и intent accuracy",
    )
    args = parser.parse_args(argv)
    run_evaluation(limit=args.limit, no_judge=args.no_judge)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
