"""Файлы данных целы: ловим опечатки до загрузки в Qdrant."""
import json
import sqlite3
from pathlib import Path

import db
from seed_db import RETIRED_DEMO

DATA = Path(__file__).resolve().parents[1] / "data"
TRANSPORT = {"bus", "tram", "trolleybus"}


def load(name):
    return json.loads((DATA / name).read_text(encoding="utf-8"))


def test_knowledge_base_valid():
    docs = load("knowledge_base.json")
    ids = [d["id"] for d in docs]
    assert len(ids) == len(set(ids)), "id документов должны быть уникальны"
    for d in docs:
        assert d["text"].strip()
        assert d["type"] in {"faq", "history"}
        if d["type"] == "history":
            assert isinstance(d["route"], int)
            assert d["transport"] in TRANSPORT


def test_rag_testset_points_to_existing_docs():
    ids = {d["id"] for d in load("knowledge_base.json")}
    for t in load("rag_testset.json"):
        assert t["question"].strip()
        assert set(t["expected_ids"]) <= ids, t


def test_schedules_valid():
    for s in load("schedules.json"):
        assert s["transport"] in TRANSPORT
        if "departures" in s:
            assert s["departures"], f"route {s['route']} has empty departures"
            for dep in s["departures"]:
                assert dep["start_time"], f"route {s['route']} departure without start_time"
                assert dep["stops"], f"route {s['route']} departure without stops"
                for stop in dep["stops"]:
                    assert stop["stop"] and stop["time"]
        else:
            assert s["stops"], f"route {s['route']} has no stops"
            for stop in s["stops"]:
                assert stop["stop"] and stop["time"]


def test_import_migrates_existing_schedules_and_retires_only_old_demo(tmp_path, monkeypatch):
    path = tmp_path / "old-schedules.sqlite"
    with sqlite3.connect(path) as old:
        old.execute("CREATE TABLE schedules (id INTEGER PRIMARY KEY, route INTEGER NOT NULL, "
                    "transport TEXT NOT NULL, seq INTEGER NOT NULL, stop TEXT NOT NULL, time TEXT NOT NULL)")
        old.executemany("INSERT INTO schedules (route, transport, seq, stop, time) VALUES (?, ?, ?, ?, ?)", [
            (3, "bus", index, stop["stop"], stop["time"]) for index, stop in enumerate(RETIRED_DEMO["stops"])
        ] + [(10, "bus", 0, "Больница", "06:40"), (5, "tram", 0, "Цирк", "06:12"),
             (99, "bus", 0, "Ручное расписание", "08:00")])
    monkeypatch.setenv("DB_PATH", str(path))
    db.add_subscription("u1", "telegram", 3, "bus")
    dataset = load("schedules.json")
    expected_trips = sum(len(item["departures"]) for item in dataset)
    for _ in range(2):
        assert db.import_schedules(dataset, retired_demo=RETIRED_DEMO) == expected_trips
        assert db.get_schedule(3, "bus") == []
        assert all(row["start_time"] for row in db.get_schedule(10, "bus"))
        assert all(row["start_time"] for row in db.get_schedule(5, "tram"))
        assert db.get_departures(74, "bus") == ["06:00", "14:00", "20:00"]
        trip = db.get_schedule(74, "bus", start_time="14:00")
        assert len(trip) == 8 and all(row["start_time"] == "14:00" for row in trip)
        assert db.get_schedule(99, "bus")[0]["stop"] == "Ручное расписание"
        assert db.list_subscriptions("u1", "telegram")[0].route == 3


def test_import_keeps_a_custom_schedule_for_retired_demo_number():
    db.replace_schedule(3, "bus", [{"stop": "Ручное расписание", "time": "08:00"}])
    db.import_schedules(load("schedules.json"), retired_demo=RETIRED_DEMO)
    assert db.get_schedule(3, "bus")[0]["stop"] == "Ручное расписание"

def test_faq_have_topic_and_history_marked_as_archive():
    for d in load("knowledge_base.json"):
        assert d.get("topic"), d["id"]
        if d["type"] == "history":
            # агент не должен принять архивный случай за текущий инцидент
            assert d["text"].startswith("Архивный случай"), d["id"]
