"""Формирование Markdown-отчёта по последнему прогону оценки."""

import json
from pathlib import Path
from typing import Any

EVAL_DIR = Path(__file__).resolve().parent
REPORT_PATH = EVAL_DIR / "report.md"


def _format_score(value: Any) -> str:
    """Форматирует числовую метрику или незаполненное значение."""
    return "—" if value is None else f"{float(value):.2f}"


def _render_report(payload: dict[str, Any]) -> str:
    """Строит Markdown с общей сводкой и таблицей вопросов."""
    summary = payload["summary"]
    results = payload["results"]
    lines = [
        "# Отчёт оценки качества ответов",
        "",
        f"Прогон: `{payload.get('created_at', 'unknown')}`",
        "",
        "## Сводка",
        "",
        f"- Вопросов: {summary['questions']}",
        f"- Средняя релевантность: {_format_score(summary['avg_relevance'])}",
        f"- Средняя фактическая точность: {_format_score(summary['avg_factuality'])}",
        f"- Средний тон: {_format_score(summary['avg_tone'])}",
        f"- Средняя итоговая оценка: {_format_score(summary['avg_overall'])}",
        f"- Доля эскалаций: {summary['escalation_rate']:.1%} "
        f"({summary['escalated_count']}/{summary['questions']})",
        f"- Средняя задержка: {_format_score(summary['avg_latency_seconds'])} с",
        f"- Доля честных отказов: {summary['honest_refusal_rate']:.1%}",
        f"- Точность intent: {summary['intent_accuracy']:.1%} "
        f"({summary['intent_correct']}/{summary['questions']})",
        "",
        "## Результаты по вопросам",
        "",
        "| ID | Вопрос | Intent (ожид./факт) | Rel. | Fact. | Tone | Overall | Latency, с | Эскалация | Reasoning |",
        "|---|---|---|---:|---:|---:|---:|---:|:---:|---|",
    ]
    for result in results:
        question = str(result["question"]).replace("|", "\\|").replace("\n", " ")
        reasoning = str(result.get("reasoning", "")).replace("|", "\\|").replace("\n", " ")
        intent = f"{result['intent']} / {result['actual_intent']}"
        lines.append(
            f"| {result['id']} | {question} | {intent} | "
            f"{_format_score(result['relevance'])} | "
            f"{_format_score(result['factuality'])} | "
            f"{_format_score(result['tone'])} | "
            f"{_format_score(result['overall'])} | "
            f"{float(result['latency_seconds']):.2f} | "
            f"{'да' if result['escalated'] else 'нет'} | {reasoning} |"
        )

    judged = [result for result in results if result["overall"] is not None]
    worst = sorted(judged, key=lambda result: float(result["overall"]))[:5]
    best = sorted(
        judged, key=lambda result: float(result["overall"]), reverse=True
    )[:5]
    for heading, selected in (("Худшие 5 вопросов", worst), ("Лучшие 5 вопросов", best)):
        lines.extend(["", f"## {heading}", ""])
        if not selected:
            lines.append("Для этого прогона LLM-оценка не выполнялась.")
            continue
        lines.extend(["| ID | Overall | Вопрос |", "|---|---:|---|"])
        for result in selected:
            question = str(result["question"]).replace("|", "\\|").replace("\n", " ")
            lines.append(
                f"| {result['id']} | {_format_score(result['overall'])} | {question} |"
            )
    lines.append("")
    return "\n".join(lines)


def generate_report(eval_dir: Path = EVAL_DIR, report_path: Path = REPORT_PATH) -> Path:
    """Читает последний JSON-прогон и записывает Markdown-отчёт."""
    result_files = sorted(eval_dir.glob("results_*.json"))
    if not result_files:
        raise FileNotFoundError(
            f"В {eval_dir} нет результатов. Сначала запустите eval/run_eval.py."
        )
    payload = json.loads(result_files[-1].read_text(encoding="utf-8"))
    report_path.write_text(_render_report(payload), encoding="utf-8")
    print(f"Отчёт сохранён: {report_path}")
    return report_path


if __name__ == "__main__":
    generate_report()
