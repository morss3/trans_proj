import db
from adapters.stop_schedule import (
    SCHEDULE_WORDS,
    STOP_WORDS,
    _fuzzy_token,
    _fuzzy_transport,
    answer_stop_schedule,
    routes_between,
    routes_to_stop,
    transfer_routes,
)


def test_fuzzy_token_recognizes_stop_and_schedule_words():
    stop = _fuzzy_token("на остановку", STOP_WORDS)
    schedule = _fuzzy_token("покажи распиание", SCHEDULE_WORDS)

    assert stop is not None and stop.group() == "остановку"
    assert schedule is not None and schedule.group() == "распиание"


def test_fuzzy_transport_recognizes_typo():
    detected = _fuzzy_transport("какой абобус едет")

    assert detected is not None
    transport, token = detected
    assert transport == "bus"
    assert token.group() == "абобус"


def test_routes_to_stop_matches_quotes_short_name_and_route_order():
    db.replace_schedule(74, "bus", [
        {"stop": "Улица Четаева", "time": "14:00"},
        {"stop": 'СК "Олимп"', "time": "14:05"},
        {"stop": "Улица Г.Тукая", "time": "14:10"},
    ], start_time="14:00")
    db.replace_schedule(28, "bus", [{"stop": "Улица Четаева", "time": "14:00"}], start_time="14:00")

    assert routes_to_stop("Четаева") == [("bus", 28, "Улица Четаева"), ("bus", 74, "Улица Четаева")]
    assert routes_to_stop("СК Олимп") == [("bus", 74, 'СК "Олимп"')]
    assert routes_to_stop("Улица Г. Тукая") == [("bus", 74, "Улица Г.Тукая")]
    assert routes_to_stop("Тукай") == [("bus", 74, "Улица Г.Тукая")]
    assert routes_to_stop("Четаев") == [("bus", 28, "Улица Четаева"), ("bus", 74, "Улица Четаева")]
    assert routes_between("СК Олимп", "Четаева") == []
    assert routes_between("Четаева", "СК Олимп") == [("bus", 74, "Улица Четаева")]


def test_routes_between_finds_stop_variants_and_transfers():
    db.replace_schedule(74, "bus", [
        {"stop": 'СК "Олимп"', "time": "14:09"},
        {"stop": "Старо-Татарская слобода", "time": "14:32"},
        {"stop": "Улица Г.Тукая", "time": "14:36"},
    ], start_time="14:09")
    db.replace_schedule(10, "bus", [
        {"stop": "Старо-Татарская слобода", "time": "14:40"},
        {"stop": 'Станция метро "Площадь Г.Тукая"', "time": "14:55"},
    ], start_time="14:40")
    db.replace_schedule(5, "tram", [
        {"stop": "Старо-Татарская слобода", "time": "14:42"},
        {"stop": "Улица Г.Тукая", "time": "14:50"},
    ], start_time="14:42")

    assert routes_between("СК Олимп", "Улица Тукая") == [("bus", 74, 'СК "Олимп"')]
    assert routes_between("СК Олимп", "Площадь Тукая") == []
    options = transfer_routes("СК Олимп", 'Станция метро "Площадь Г.Тукая"')
    assert ("bus", 74, "Старо-Татарская слобода", "bus", 10,
            'Станция метро "Площадь Г.Тукая"') in options


def test_answer_stop_schedule_with_transport_typo():
    db.replace_schedule(3, "bus", [{"stop": "Больница", "time": "06:40"}])

    answer = answer_stop_schedule(
        "Какой абобус приедет на остановку Больница в 06:40?"
    )

    assert answer is not None
    assert "Автобус №3" in answer.text
    assert "Больница" in answer.text
