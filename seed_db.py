# seed_db.py — заполняет SQLite расписаниями (data/schedules.json)
# Запуск:
#   python seed_db.py          — только расписания
#   python seed_db.py --demo   — ещё и демо-инцидент "ДТП на Ленина, трамвай 5" (как в старых моках)

import json
import sys
from pathlib import Path

from dotenv import load_dotenv

from contract import ParsedEvent
from db import confirm_incident, import_schedules, init_db, seed_streets

ROOT = Path(__file__).resolve().parent
RETIRED_DEMO = {
    "route": 3,
    "transport": "bus",
    "stops": [
        {"stop": "Площадь", "time": "06:20"},
        {"stop": "Мост", "time": "06:29"},
        {"stop": "Пушкина", "time": "06:36"},
        {"stop": "Стадион", "time": "06:44"},
    ],
}


def main() -> None:
    load_dotenv(ROOT / ".env")
    init_db()
    streets = json.loads((ROOT / "data" / "streets.json").read_text(encoding="utf-8"))
    seed_streets(streets)
    print(f"Улиц загружено: {len(streets)}")
    if "--streets-only" in sys.argv:
        return

    schedules = json.loads((ROOT / "data" / "schedules.json").read_text(encoding="utf-8"))
    departures_count = import_schedules(schedules, retired_demo=RETIRED_DEMO)
    print(f"Расписаний (рейсов) загружено: {departures_count}")

    if "--demo" in sys.argv:
        inc = confirm_incident(
            ParsedEvent(route=5, transport="tram", reason="ДТП на проспекте Ленина",
                        confidence=1.0, raw_text="demo"),
            dispatcher_id="seed",
        )
        print(f"Демо-инцидент: id={inc.id}")


if __name__ == "__main__":
    main()
