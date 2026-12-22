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


from journeys import stop_key as _stop_key


def routes_to_stop(
    stop_name: str,
    transport: TransportType | None = None,
    route: int | None = None,
) -> list[tuple[TransportType, int, str]]:
    canonical = db.find_schedule_stop(stop_name)
    if canonical is None:
        return []
    target_key = _stop_key(canonical)
    all_stops = {
        candidate for candidate in db.find_schedule_stops(stop_name)
        if _stop_key(candidate) == target_key
    } or {canonical}
    transports = (transport,) if transport else tuple(TRANSPORT_LABELS)
    matches = {}
    for kind in transports:
        routes = [route] if route is not None else db.list_schedule_routes(kind, limit=-1)
        for route_number in routes:
            for stop in db.get_schedule(route_number, kind):
                if stop["stop"] in all_stops:
                    matches[(kind, route_number)] = stop["stop"]
                    break
    return [(kind, route, name) for (kind, route), name in matches.items()]


def _stop_sequences(transport: TransportType, route: int) -> list[list[str]]:
    runs: dict[str, list[str]] = {}
    for stop in db.get_schedule(route, transport):
        runs.setdefault(stop.get("start_time") or "", []).append(stop["stop"])
    return list(runs.values())


def _matched_stops(stop_name: str) -> list[str]:
    matches = db.find_schedule_stops(stop_name)
    if matches:
        return matches
    canonical = db.find_schedule_stop(stop_name)
    return [canonical] if canonical else []


def _sequences_for(transport: TransportType | None) -> dict[tuple[TransportType, int], list]:
    kinds = (transport,) if transport else tuple(TRANSPORT_LABELS)
    result = {}
    for kind in kinds:
        for number in db.list_schedule_routes(kind, limit=-1):
            result[(kind, number)] = _stop_sequences(kind, number)
    return result


def routes_between(
    origin_stop: str,
    destination_stop: str,
    transport: TransportType | None = None,
    route: int | None = None,
) -> list[tuple[TransportType, int, str]]:
    """Маршруты, где есть рейс с origin_stop раньше destination_stop по ходу движения."""
    origins = _matched_stops(origin_stop)
    destinations = set(_matched_stops(destination_stop))
    if not origins or not destinations:
        return []
    result = []
    seen = set()
    for (kind, number), sequences in _sequences_for(transport).items():
        if route is not None and number != route:
            continue
        for stops in sequences:
            for origin in origins:
                if origin not in stops:
                    continue
                start = stops.index(origin)
                if any(
                    destination in stops and stops.index(destination) > start
                    for destination in destinations
                ):
                    key = (kind, number, origin)
                    if key not in seen:
                        seen.add(key)
                        result.append(key)
                    break
    return result


def transfer_routes(
    origin_stop: str,
    destination_stop: str,
    transport: TransportType | None = None,
    route: int | None = None,
) -> list[tuple[TransportType, int, str, TransportType, int, str]]:
    """Варианты с одной пересадкой: рейс, остановка пересадки и второй рейс."""
    origins = _matched_stops(origin_stop)
    destinations = set(_matched_stops(destination_stop))
    if not origins or not destinations:
        return []
    sequences = _sequences_for(transport)
    first_keys = list(sequences)
    if route is not None:
        first_keys = [
            key for key in sequences
            if key[1] == route and (transport is None or key[0] == transport)
        ]
    options = []
    seen = set()
    for first_key in first_keys:
        for first in sequences[first_key]:
            for origin in origins:
                if origin not in first:
                    continue
                start = first.index(origin)
                for transfer in first[start + 1:]:
                    if transfer in destinations:
                        continue
                    for second_key, second_sequences in sequences.items():
                        if second_key == first_key:
                            continue
                        for second in second_sequences:
                            if transfer not in second:
                                continue
                            point = second.index(transfer)
                            for destination in destinations:
                                if destination in second and second.index(destination) > point:
                                    key = (*first_key, transfer, *second_key, destination)
                                    if key not in seen:
                                        seen.add(key)
                                        options.append(key)
                                    break
    return options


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
