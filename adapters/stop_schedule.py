"""Ответ о времени на остановке по локальному расписанию пассажира."""

import re

import db
from adapters.passenger import TRANSPORT_LABELS, parse_route_number
from contract import AgentResponse, TransportType
from rapidfuzz import fuzz

CLOCK = re.compile(r"(?<![\d:])([01]?\d|2[0-3]):([0-5]\d)(?![\d:])", re.ASCII)
WORD = re.compile(r"[а-яё]+", re.IGNORECASE)
STOP_WORDS = ("остановка", "остановку", "остановке", "остановки", "остановкой", "остановок")
SCHEDULE_WORDS = (
    "расписание", "расписания", "расписанию", "расписанием", "расписании", "расписаний"
)
SCHEDULE_ACTION = re.compile(
    r"\b(?:приед|приб(?:уд|ыт)|пройд|отправ|рейс)\w*", re.IGNORECASE
)
INCIDENT_WORD = re.compile(r"\b(?:почему|задерж|опаздыв|не\s+(?:приед|приб|прид))\w*", re.IGNORECASE)
ROUTE = re.compile(r"^\s*(?:№\s*)?([0-9]{1,19})(?![\d:])")
TRANSPORT_WORDS: dict[TransportType, tuple[str, ...]] = {
    "bus": ("автобус", "автобуса", "автобусе", "автобусом", "автобусы", "автобусов"),
    "tram": ("трамвай", "трамвая", "трамвае", "трамваем", "трамваи", "трамваев"),
    "trolleybus": (
        "троллейбус", "троллейбуса", "троллейбусе", "троллейбусом", "троллейбусы"
    ),
}


def _stop_key(name: str) -> str:
    return " ".join(name.casefold().replace("ё", "е").split())


def _fuzzy_token(text: str, candidates: tuple[str, ...]):
    for token in WORD.finditer(text):
        if max(fuzz.ratio(token.group().casefold(), candidate) for candidate in candidates) >= 76:
            return token
    return None


def _fuzzy_transport(text: str) -> tuple[TransportType, re.Match[str]] | None:
    for token in WORD.finditer(text):
        for transport, words in TRANSPORT_WORDS.items():
            if max(fuzz.ratio(token.group().casefold(), word) for word in words) >= 76:
                return transport, token
    return None


def answer_stop_schedule(question: str) -> AgentResponse | None:
    clock = CLOCK.search(question)
    place = _fuzzy_token(question, STOP_WORDS)
    has_schedule_word = _fuzzy_token(question, SCHEDULE_WORDS) or SCHEDULE_ACTION.search(question)
    if not clock or not place or not has_schedule_word or INCIDENT_WORD.search(question):
        return None

    stop_end = clock.start() if clock.start() >= place.end() else len(question)
    stop_name = re.sub(r"\s+в\s*$", "", question[place.end():stop_end], flags=re.IGNORECASE)
    stop_name = stop_name.strip(' \t\n«»"“”!?.,')
    if not stop_name or len(stop_name) > 120:
        return None

    context = question[:place.start()] + " " + question[stop_end:]
    kind = _fuzzy_transport(context)
    if kind:
        transport, token = kind
        transports = (transport,)
        route_match = ROUTE.match(context[token.end():])
        selected_route = parse_route_number(route_match.group(1)) if route_match else None
    else:
        transports = tuple(TRANSPORT_LABELS)
        selected_route = None

    time = f"{int(clock.group(1)):02d}:{clock.group(2)}"
    matches: dict[tuple[TransportType, int], str] = {}
    for stop in db.list_routes_serving_stop(stop_name):
        transport = stop["transport"]
        if (
            transport in transports
            and (selected_route is None or stop["route"] == selected_route)
            and stop["time"].strip().zfill(5) == time
        ):
            matches[(transport, stop["route"])] = stop["stop"]

    if not matches:
        return AgentResponse(
            f"В загруженном расписании нет подходящих рейсов на остановке «{stop_name}» в {time}."
        )

    display_name = next(iter(matches.values()))
    routes_text = "\n".join(f"{TRANSPORT_LABELS[transport]} №{route}" for transport, route in matches)
    return AgentResponse(f"По расписанию в {time} на остановке «{display_name}»\n{routes_text}")
