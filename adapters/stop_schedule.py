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
FUZZY_THRESHOLD = 75


def _fuzzy_token(text: str, candidates: tuple[str, ...]) -> re.Match[str] | None:
    best_match = None
    best_score = 0
    for match in WORD.finditer(text):
        token = _stop_key(match.group())
        for candidate in candidates:
            if abs(len(token) - len(candidate)) > 2:
                continue
            score = fuzz.ratio(token, candidate)
            if score > best_score:
                best_match = match
                best_score = score
    return best_match if best_score >= FUZZY_THRESHOLD else None


def _fuzzy_transport(
    text: str,
) -> tuple[TransportType, re.Match[str]] | None:
    best_match = None
    best_transport = None
    best_score = 0
    for match in WORD.finditer(text):
        token = _stop_key(match.group())
        for transport, variants in TRANSPORT_WORDS.items():
            for variant in variants:
                if abs(len(token) - len(variant)) > 2:
                    continue
                score = fuzz.ratio(token, variant)
                if score > best_score:
                    best_match = match
                    best_transport = transport
                    best_score = score
    if best_score < FUZZY_THRESHOLD or best_match is None or best_transport is None:
        return None
    return best_transport, best_match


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
