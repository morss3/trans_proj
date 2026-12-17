from adapters import subscriptions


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