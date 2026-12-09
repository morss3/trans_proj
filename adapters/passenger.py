"""Общие операции интерфейсов пассажира."""

import logging
from sqlite3 import Error as SQLiteError

import db
from contract import AgentResponse, Platform, TransportType

logger = logging.getLogger(__name__)

TRANSPORT_LABELS: dict[TransportType, str] = {
    "bus": "🚌 Автобус",
    "tram": "🚋 Трамвай",
    "trolleybus": "🚎 Троллейбус",
}


def parse_route_number(text: str) -> int | None:
    value = text.strip()
    if not (len(value) <= 19 and value.isascii() and value.isdecimal()):
        return None
    route = int(value)
    return route if 0 < route < 2**63 else None


def remember_reply(
    user_id: str, platform: Platform, question: str, response: AgentResponse
) -> tuple[str, int | None]:
    reply = response.text.strip()
    if not reply:
        return "Пока не удалось найти ответ. Попробуй уточнить вопрос.", None
    try:
        dialog_id = db.log_dialog(user_id, platform, question, reply, response.escalated)
    except SQLiteError as error:
        logger.warning("Не удалось сохранить ответ для оценки (%s)", type(error).__name__)
        dialog_id = None
    return reply, dialog_id


def rate_reply(dialog_id: int, score: int, user_id: str, platform: Platform) -> str:
    try:
        saved = db.set_rating(dialog_id, score, passenger=(user_id, platform))
    except SQLiteError as error:
        logger.warning("Не удалось сохранить оценку (%s)", type(error).__name__)
        return "Оценку пока не удалось сохранить. Попробуй ещё раз."
    return f"Спасибо! Оценка {score}/5 сохранена." if saved else "Эта оценка недоступна для твоего аккаунта."
