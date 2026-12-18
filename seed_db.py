# seed_db.py — заполняет SQLite расписаниями (data/schedules.json)
# Запуск:
#   python seed_db.py          — только расписания
#   python seed_db.py --demo   — ещё и демо-инцидент "ДТП на Ленина, трамвай 5" (как в старых моках)

import json
import sys
from pathlib import Path

from dotenv import load_dotenv

from contract import ParsedEvent
from db import confirm_incident, init_db, replace_schedule, seed_streets

ROOT = Path(__file__).resolve().parent


def main() -> None:
    load_dotenv(ROOT / ".env")
    init_db()
    streets = json.loads((ROOT / "data" / "streets.json").read_text(encoding="utf-8"))
    seed_streets(streets)
    print(f"Улиц загружено: {len(streets)}")
    if "--streets-only" in sys.argv:
        return

    schedules = json.loads((ROOT / "data" / "schedules.json").read_text(encoding="utf-8"))
    departures_count = 0
    for s in schedules:
        if "departures" in s:
            for dep in s["departures"]:
                replace_schedule(
                    s["route"],
                    s["transport"],
                    dep["stops"],
                    start_time=dep["start_time"],
                )
                departures_count += 1
        else:
            replace_schedule(s["route"], s["transport"], s["stops"])
            departures_count += 1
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