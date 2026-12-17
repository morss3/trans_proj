"""Ответ о времени на остановке по локальному расписанию пассажира."""

import re

import db
from adapters.passenger import TRANSPORT_LABELS, parse_route_number
from contract import AgentResponse, TransportType

CLOCK = re.compile(r"(?<![\d:])([01]?\d|2[0-3]):([0-5]\d)(?![\d:])", re.ASCII)
STOP = re.compile(r"\bостановк(?:а|у|е|и|ой)\s+", re.IGNORECASE)
SCHEDULE_WORD = re.compile(
    r"\b(?:расписан|приед|приб(?:уд|ыт)|пройд|отправ|рейс)\w*", re.IGNORECASE
)
INCIDENT_WORD = re.compile(r"\b(?:почему|задерж|опаздыв|не\s+(?:приед|приб|прид))\w*", re.IGNORECASE)
TRANSPORT = re.compile(r"\b(автобус|трамва|троллейбус)\w*\b", re.IGNORECASE)
ROUTE = re.compile(r"^\s*(?:№\s*)?([0-9]{1,19})(?![\d:])")
TRANSPORT_CODES: dict[str, TransportType] = {
    "автобус": "bus",
    "трамва": "tram",
    "троллейбус": "trolleybus",
}


def _stop_key(name: str) -> str:
    return " ".join(name.casefold().replace("ё", "е").split())


def routes_to_stop(
    stop_name: str,
    transport: TransportType | None = None,
    route: int | None = None,
) -> list[tuple[TransportType, int, str]]:
    target = _stop_key(stop_name)
    transports = (transport,) if transport else tuple(TRANSPORT_LABELS)
    matches = {}
    for kind in transports:
        routes = [route] if route is not None else db.list_schedule_routes(kind, limit=-1)
        for route_number in routes:
            for stop in db.get_schedule(route_number, kind):
                if _stop_key(stop["stop"]) == target:
                    matches[(kind, route_number)] = stop["stop"]
    return [(kind, route, name) for (kind, route), name in matches.items()]


def answer_stop_schedule(question: str) -> AgentResponse | None:
    clock = CLOCK.search(question)
    place = STOP.search(question)
    if not clock or not place or not SCHEDULE_WORD.search(question) or INCIDENT_WORD.search(question):
        return None

    stop_end = clock.start() if clock.start() >= place.end() else len(question)
    stop_name = re.sub(r"\s+в\s*$", "", question[place.end():stop_end], flags=re.IGNORECASE)
    stop_name = stop_name.strip(' \t\n«»"“”!?.,')
    if not stop_name or len(stop_name) > 120:
        return None

    context = question[:place.start()] + " " + question[stop_end:]
    kind = TRANSPORT.search(context)
    if kind:
        transports = (TRANSPORT_CODES[kind.group(1).lower()],)
        route_match = ROUTE.match(context[kind.end():])
        selected_route = parse_route_number(route_match.group(1)) if route_match else None
    else:
        transports = tuple(TRANSPORT_LABELS)
        selected_route = None

    time = f"{int(clock.group(1)):02d}:{clock.group(2)}"
    stop_key = _stop_key(stop_name)
    matches: dict[tuple[TransportType, int], str] = {}
    for transport in transports:
        # SQLite LIMIT -1 возвращает все маршруты, а не только кнопки первого меню.
        routes = [selected_route] if selected_route else db.list_schedule_routes(transport, limit=-1)
        for route in routes:
            for stop in db.get_schedule(route, transport):
                if _stop_key(stop["stop"]) == stop_key and stop["time"].strip().zfill(5) == time:
                    matches[(transport, route)] = stop["stop"]

    if not matches:
        return AgentResponse(
            f"В загруженном расписании нет подходящих рейсов на остановке «{stop_name}» в {time}."
        )

    display_name = next(iter(matches.values()))
    routes_text = "\n".join(f"{TRANSPORT_LABELS[transport]} №{route}" for transport, route in matches)
    return AgentResponse(f"По расписанию в {time} на остановке «{display_name}»\n{routes_text}")
