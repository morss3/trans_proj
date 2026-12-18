"""Статусы пассажирских сообщений и команды для их проверки."""

import db

REPORT_COMMANDS = ("status", "cancel_report")
REPORT_STATUSES = {
    "pending": "на проверке у диспетчера",
    "approved": "подтверждено диспетчером",
    "rejected": "отклонено диспетчером",
}


def report_status(user_id: str, platform: str, proposal_id: int | None = None) -> str:
    """Формирует статус одного сообщения или список последних пяти."""
    proposals = db.list_passenger_proposals(user_id, platform, proposal_id)
    if not proposals:
        if proposal_id is not None:
            return f"Сообщение №{proposal_id} не найдено среди твоих обращений."
        return "У тебя пока нет сообщений, переданных диспетчеру."

    lines = []
    for item in proposals:
        street = f" · {item['street']}" if item['street'] else ""
        lines.append(f"Сообщение №{item['id']}{street} — {REPORT_STATUSES[item['status']]}.")
    return "\n".join(lines) if proposal_id is not None else "Твои последние сообщения:\n" + "\n".join(lines)


def reply_to_report_command(user_id: str, platform: str, text: str) -> str | None:
    """Разбирает команды /status и /cancel_report без обращения к модели."""
    parts = text.split(maxsplit=1)
    if not parts:
        return None
    command = parts[0].casefold().partition("@")[0]
    if command == "/cancel_report":
        if db.cancel_report_draft(user_id, platform):
            return "Черновик сообщения отменён."
        return "У тебя нет незавершённого сообщения."
    if command != "/status":
        return None
    value = parts[1].strip().removeprefix("№").strip() if len(parts) == 2 else ""
    if not value:
        return report_status(user_id, platform)
    if not (value.isascii() and value.isdecimal() and len(value) <= 19 and 0 < int(value) < 2**63):
        return "Укажи номер, например /status 7, или отправь /status для списка."
    return report_status(user_id, platform, int(value))
