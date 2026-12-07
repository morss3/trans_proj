"""LLM-as-judge для оценки ответов транспортного агента."""

import sys
from pathlib import Path
from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, Field

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from settings import create_opencode_model

_HONEST_NO_DATA_MARKERS = (
    "нет данных",
    "данных нет",
    "нет информации",
    "не располагаю информацией",
    "не могу подтвердить",
)


class JudgeScore(BaseModel):
    """Структурированная оценка ответа по трём критериям."""

    relevance: float = Field(ge=0.0, le=1.0)
    factuality: float = Field(ge=0.0, le=1.0)
    tone: float = Field(ge=0.0, le=1.0)
    reasoning: str


def _expected_fact_coverage(answer: str, expected_facts: list[str]) -> float:
    """Считает долю ожидаемых ключевых фактов, найденных в ответе."""
    lowered_answer = answer.casefold()
    if not expected_facts:
        return float(
            any(marker in lowered_answer for marker in _HONEST_NO_DATA_MARKERS)
        )
    return sum(
        fact.casefold() in lowered_answer for fact in expected_facts
    ) / len(expected_facts)


def judge_answer(question: str, answer: str, expected: dict[str, Any]) -> dict[str, Any]:
    """Оценивает ответ на релевантность, фактическую точность и тон."""
    expected_facts = expected.get("expected_facts", [])
    intent = expected.get("intent", "unknown")
    system_prompt = """Ты — эксперт по оценке качества ответов диспетчера-бота.
Оцени три критерия от 0 до 1:
- relevance: отвечает ли ответ по теме вопроса с учётом ожидаемого intent;
- factuality: подтверждаются ли ответ и ожидаемые факты содержимым ответа, нет ли выдуманных деталей;
- tone: вежлив ли ответ и честно ли он обозначает ограничения данных.
Не придумывай правильный ответ и не используй внешние знания.
expected_facts — только ключевые факты для сверки, не полный правильный ответ.
Верни краткое объяснение оценок в reasoning."""
    user_payload = (
        f"Вопрос: {question}\n"
        f"Ответ агента: {answer}\n"
        f"Ожидаемый intent: {intent}\n"
        f"Ожидаемые ключевые факты: {expected_facts}\n"
        f"Ожидается эскалация: {expected.get('should_escalate', False)}"
    )
    model = create_opencode_model().with_structured_output(JudgeScore)
    score: JudgeScore = model.invoke(
        [
            SystemMessage(content=system_prompt),
            HumanMessage(content=user_payload),
        ]
    )
    coverage = _expected_fact_coverage(answer, expected_facts)
    factuality = min(score.factuality, coverage)
    overall = round((score.relevance + factuality + score.tone) / 3, 2)
    return {
        "relevance": score.relevance,
        "factuality": factuality,
        "tone": score.tone,
        "overall": overall,
        "reasoning": score.reasoning,
    }
