"""Сквозная проверка от сообщения диспетчера до ответа пассажиру."""

import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from core import ask, confirm_incident, get_active_incidents, process_event


def run_e2e() -> None:
    message = "ДТП на Ленина, трамвай 5 стоит"
    with TemporaryDirectory() as temp_dir:
        with patch.dict(os.environ, {"DB_PATH": str(Path(temp_dir) / "e2e.db")}):
            event = process_event(message, "dispatcher-test")
            print(f"[ДИСПЕТЧЕР] Маршрут {event.route}, {event.transport}: {event.reason}")
            incident = confirm_incident(event, "dispatcher-test")
            assert any(item.id == incident.id for item in get_active_incidents(5, "tram"))

            answer = ask("passenger-test", "telegram", "Почему трамвай 5 стоит на Ленина?")
            print(f"[БОТ] {answer.text}")
            assert "ДТП" in answer.text or "Ленина" in answer.text, answer.text

    print("ТЕСТ ПРОЙДЕН: бот ответил по инциденту из SQLite.")


if __name__ == "__main__":
    run_e2e()
