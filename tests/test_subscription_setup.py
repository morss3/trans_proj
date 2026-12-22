import json
from dataclasses import asdict
from pathlib import Path

import pytest

from adapters import subscriptions
from journeys import JourneyError, reply_to_command


class FakeModel:
    def __init__(self, result):
        self.result = result

    def with_structured_output(self, schema, *, method):
        assert schema is subscriptions.TripExtraction
        assert method == "json_mode"
        return self

    def invoke(self, messages):
        assert "Не угадывай отсутствующие" in messages[0].content
        assert "JSON-объект" in messages[0].content
        return self.result


def seed_project_schedule():
    data = Path(__file__).resolve().parents[1] / "data"
    subscriptions.db.seed_streets(json.loads((data / "streets.json").read_text(encoding="utf-8")))
    subscriptions.db.import_schedules(json.loads((data / "schedules.json").read_text(encoding="utf-8")))


def test_personal_setup_extracts_multiple_trips_and_weekdays(monkeypatch):
    extraction = subscriptions.TripExtraction(
        trips=[
            subscriptions.ExtractedTrip(
                route=5, transport="bus", weekdays=[0, 1, 2, 3, 4]
            ),
            subscriptions.ExtractedTrip(
                route=3, transport="tram", weekdays=[1, 3]
            ),
        ]
    )
    monkeypatch.setattr(
        subscriptions, "create_opencode_model", lambda: FakeModel(extraction)
    )
    monkeypatch.setattr(
        subscriptions.db,
        "list_schedule_routes",
        lambda transport, limit: {"bus": [5], "tram": [3]}[transport],
    )

    proposal, summary = subscriptions.prepare_personal_setup(
        "По будням езжу на работу на 5 автобусе, по вторникам и четвергам в зал на 3 трамвае"
    )

    assert [(trip.route, trip.transport, trip.days_mask) for trip in proposal] == [
        (5, "bus", 31),
        (3, "tram", (1 << 1) | (1 << 3)),
    ]
    assert "Автобус №5 · пн–пт" in summary
    assert "Трамвай №3 · Вт, Чт" in summary
    assert "Сохранить?" in summary


def test_personal_setup_does_not_guess_missing_fields(monkeypatch):
    extraction = subscriptions.TripExtraction(
        trips=[subscriptions.ExtractedTrip(route=None, transport="tram", weekdays=[1])]
    )
    monkeypatch.setattr(
        subscriptions, "create_opencode_model", lambda: FakeModel(extraction)
    )
    monkeypatch.setattr(
        subscriptions.db,
        "list_schedule_routes",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("Incomplete trips must not be validated or saved")
        ),
    )

    proposal, message = subscriptions.prepare_personal_setup("Езжу на трамвае")

    assert proposal is None
    assert "Не хватает данных" in message


def test_personal_setup_rejects_route_missing_from_schedule(monkeypatch):
    extraction = subscriptions.TripExtraction(
        trips=[
            subscriptions.ExtractedTrip(
                route=99, transport="tram", weekdays=[1, 3]
            )
        ]
    )
    monkeypatch.setattr(
        subscriptions, "create_opencode_model", lambda: FakeModel(extraction)
    )
    monkeypatch.setattr(subscriptions.db, "list_schedule_routes", lambda *args, **kwargs: [3])

    proposal, message = subscriptions.prepare_personal_setup("По вторникам трамвай 99")

    assert proposal is None
    assert "не найден в расписании" in message


def test_setup_checks_both_street_directions_in_the_project_schedule(monkeypatch):
    seed_project_schedule()
    weekdays = [0, 1, 2, 3, 4]
    extracted = subscriptions.TripExtraction(trips=[
        subscriptions.ExtractedTrip(origin="улица Карла Маркса", destination="улица Салимжанова",
                                    weekdays=weekdays, time_from="08:30", time_to="09:30"),
        subscriptions.ExtractedTrip(origin="Салимжанова", destination="Карла Маркса",
                                    weekdays=weekdays, time_from="18:30", time_to="19:30"),
    ], excluded_transports=["tram"])
    monkeypatch.setattr(subscriptions, "create_opencode_model", lambda: FakeModel(extracted))

    proposal, reply = subscriptions.prepare_personal_setup(
        "Без трамваев. По будням в 9 еду с улицы Карла Маркса на Салимжанова. Обратно в 19:00."
    )

    assert proposal is None
    assert "Исключила транспорт: трамвай" in reply
    assert "Карла Маркса → Салимжанова · 08:30–09:30" in reply
    assert "Салимжанова → Карла Маркса · 18:30–19:30" in reply
    assert reply.count("Подходящей поездки по загруженному расписанию") == 2
    assert "Сохранить?" not in reply


def test_setup_can_confirm_the_evening_trip_when_the_morning_one_is_unavailable(monkeypatch):
    seed_project_schedule()
    weekdays = [0, 1, 2, 3, 4]
    extracted = subscriptions.TripExtraction(trips=[
        subscriptions.ExtractedTrip(origin="Карла Маркса", destination="Татарстан",
                                    weekdays=weekdays, time_from="06:30", time_to="07:30"),
        subscriptions.ExtractedTrip(origin="Татарстан", destination="Карла Маркса",
                                    weekdays=weekdays, time_from="18:30", time_to="19:30"),
    ], excluded_transports=["tram"])
    monkeypatch.setattr(subscriptions, "create_opencode_model", lambda: FakeModel(extracted))

    proposal, reply = subscriptions.prepare_personal_setup(
        "По будням в 7 еду с Карла Маркса на Татарстан. Обратно в 19:00. Без трамваев."
    )
    assert "Могу сохранить найденную часть" in reply
    assert "Автобус №10: 19:27 Старо-Татарская слобода → 19:42 Улица Гоголя" in reply
    assert "Сохранить?" in reply
    assert subscriptions.db.list_subscriptions("17", "telegram") == []
    assert "пока нет" in reply_to_command("17", "telegram", "/trips")

    restored = [subscriptions.SubscriptionDraft.from_state(asdict(item)) for item in proposal]
    assert subscriptions.save_personal_setup("17", "telegram", restored)
    assert subscriptions.save_personal_setup("17", "telegram", restored)
    sub, = subscriptions.db.list_subscriptions("17", "telegram")
    assert (sub.route, sub.days_mask, sub.time_from, sub.time_to) == (10, 31, "18:57", "20:12")
    saved = reply_to_command("17", "telegram", "/trips")
    assert "Старо-Татарская слобода → Улица Гоголя" in saved
    assert "пн, вт, ср, чт, пт" in saved
    assert saved.count("Автобус №10") == 1


def test_setup_rolls_back_subscriptions_if_the_confirmed_run_has_changed():
    proposal = [subscriptions.SubscriptionDraft(
        10, "bus", 31, "19:27", "19:42",
        (subscriptions.JourneyDraft("Старо-Татарская слобода", "Улица Гоголя", "19:27", 31),),
    )]
    with pytest.raises(JourneyError):
        subscriptions.save_personal_setup("17", "telegram", proposal)
    assert subscriptions.db.list_subscriptions("17", "telegram") == []
    assert "пока нет" in reply_to_command("17", "telegram", "/trips")


def test_street_setup_uses_verified_boarding_times_and_excludes_tram(monkeypatch):
    db = subscriptions.db
    db.seed_streets([
        {"street": "Карла Маркса", "stops": ["Улица Гоголя"], "routes": [{"transport": "bus", "route": 22}]},
        {"street": "Салимжанова", "stops": ["Торговые ряды Алтын"], "routes": [{"transport": "trolleybus", "route": 6}]},
    ])
    db.replace_schedule(22, "bus", [
        {"stop": "Улица Гоголя", "time": "09:29"}, {"stop": "Дворец", "time": "09:33"},
    ], start_time="09:29")
    db.replace_schedule(6, "trolleybus", [
        {"stop": "Дворец", "time": "09:38"}, {"stop": "Торговые ряды \"Алтын\"", "time": "09:56"},
    ], start_time="09:38")
    db.replace_schedule(4, "tram", [
        {"stop": "Улица Гоголя", "time": "09:00"}, {"stop": "Торговые ряды \"Алтын\"", "time": "09:10"},
    ], start_time="09:00")
    trip = subscriptions.ExtractedTrip(origin="Карла Маркса", destination="Салимжанова",
                                       weekdays=[0, 1, 2, 3, 4], time_from="08:30", time_to="09:30")
    excluded = subscriptions.TripExtraction(trips=[trip], excluded_transports=["tram"])
    monkeypatch.setattr(subscriptions, "create_opencode_model", lambda: FakeModel(excluded))

    proposal, reply = subscriptions.prepare_personal_setup("По будням на работу к Салимжанова, без трамвая")
    assert "Автобус №22: 09:29 Улица Гоголя → 09:33 Дворец" in reply
    assert "Троллейбус №6: 09:38 Дворец → 09:56 Торговые ряды" in reply
    assert "Трамвай №4" not in reply
    assert "Сохранить?" in reply
    assert db.list_subscriptions("17", "telegram") == []
    subscriptions.save_personal_setup("17", "telegram", proposal)
    assert {(item.route, item.days_mask, item.time_from, item.time_to)
            for item in db.list_subscriptions("17", "telegram")} == {
        (22, 31, "08:59", "10:03"), (6, 31, "09:08", "10:26"),
    }
