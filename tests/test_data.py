"""Файлы данных целы: ловим опечатки до загрузки в Qdrant."""
import json
from pathlib import Path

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

def test_faq_have_topic_and_history_marked_as_archive():
    for d in load("knowledge_base.json"):
        assert d.get("topic"), d["id"]
        if d["type"] == "history":
            # агент не должен принять архивный случай за текущий инцидент
            assert d["text"].startswith("Архивный случай"), d["id"]
