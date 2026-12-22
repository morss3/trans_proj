"""Совпадения в пассажирских наблюдениях для проверки диспетчером."""

import json
from datetime import datetime, timedelta

from rapidfuzz import fuzz

import db

MATCH_WINDOW = timedelta(minutes=90)
LABELS = {"bus": "Автобус", "tram": "Трамвай", "trolleybus": "Троллейбус"}


class ReviewError(ValueError):
    pass


def _field(item, name, default=None):
    """Читает поле и из словаря, и из sqlite3.Row."""
    try:
        value = item[name]
    except (KeyError, IndexError):
        return default
    return default if value is None else value


def _routes(item):
    values = _field(item, "affected_routes", [])
    if isinstance(values, str):
        values = json.loads(values)
    return {(route["transport"], route["route"]) for route in values}


def _locations(item):
    """Улицы и остановки наблюдения: своя улица и улица остановки из справочника."""
    streets, stops = set(), set()
    street = db._street_key(_field(item, "street", ""))
    if street:
        streets.add(street)
    stop = str(_field(item, "block_from", "")).strip()
    if stop:
        stops.add(db._street_key(stop))
        directory_street = db.lookup_directory_stop(stop)[0]
        if directory_street:
            streets.add(db._street_key(directory_street))
    return streets, stops


def _similar_reasons(primary, candidate):
    first = _field(primary, "reason", "")
    second = _field(candidate, "reason", "")
    return bool(first and second and fuzz.token_set_ratio(first, second) >= 75)


def evidence(primary, candidate):
    if (primary["platform"], primary["user_id"]) == (candidate["platform"], candidate["user_id"]):
        return None
    try:
        elapsed = abs(datetime.fromisoformat(primary["created_at"])
                      - datetime.fromisoformat(candidate["created_at"]))
    except (TypeError, ValueError):
        return None
    if elapsed > MATCH_WINDOW:
        return None

    primary_streets, primary_stops = _locations(primary)
    candidate_streets, candidate_stops = _locations(candidate)
    shared_streets = primary_streets & candidate_streets
    shared_stops = primary_stops & candidate_stops
    shared_routes = _routes(primary) & _routes(candidate)
    similar = _similar_reasons(primary, candidate)

    if not (shared_streets or shared_stops):
        both_located = (primary_streets or primary_stops) and (candidate_streets or candidate_stops)
        if both_located or not (shared_routes and similar):
            return None
        return "Совпали маршруты и описание причины."

    parts = []
    if shared_streets:
        parts.append(f"Улица: {_field(primary, 'street') or _field(candidate, 'street')}.")
    else:
        stop_name = _field(primary, "block_from") or _field(candidate, "block_from")
        parts.append(f"Остановка: {stop_name}.")
    parts.append(f"Интервал между сообщениями: {int(elapsed.total_seconds() // 60)} мин.")
    if shared_routes:
        routes = ", ".join(f"{LABELS[one]} №{two}" for one, two in sorted(shared_routes))
        parts.append(f"Общие маршруты: {routes}.")
    if similar:
        parts.append("Похожие описания причины.")
    return " ".join(parts)


def suggestions(proposals):
    ordered = sorted(proposals, key=lambda item: (item["created_at"] or "", item["id"]))
    return {
        item["id"]: [
            (candidate, why)
            for candidate in ordered
            if candidate["id"] != item["id"] and (why := evidence(item, candidate))
        ]
        for item in ordered
    }


def selected_reports(connection, primary, ids):
    reports = [primary["id"]]
    authors = {(primary["platform"], primary["user_id"])}
    for number in dict.fromkeys(ids):
        row = connection.execute(
            "SELECT * FROM incident_proposals WHERE id=? AND status='pending'", (number,),
        ).fetchone()
        if not row or not evidence(primary, row):
            raise ReviewError("Одно из выбранных наблюдений уже рассмотрено или не совпадает с основным.")
        author = (row["platform"], row["user_id"])
        if author in authors:
            raise ReviewError("Для объединения выберите по одному наблюдению от каждого пассажира.")
        reports.append(number)
        authors.add(author)
    return reports


def review_summary(item):
    with db.get_conn() as connection:
        if item.group_id:
            condition, value = "incidents.group_id=?", item.group_id
        else:
            condition, value = "p.incident_id=?", item.id
        rows = connection.execute(
            f"SELECT p.id,p.raw_text,p.created_at,p.reviewed_at FROM incident_proposals p "
            f"JOIN incidents ON p.incident_id=incidents.id WHERE {condition} "
            "ORDER BY p.created_at,p.id",
            (value,),
        ).fetchall()
    if not rows:
        return None
    elapsed = datetime.fromisoformat(rows[0]["reviewed_at"]) - datetime.fromisoformat(rows[0]["created_at"])
    seconds = max(0, int(elapsed.total_seconds()))
    return dict(observations=rows, minutes=seconds // 60, seconds=seconds % 60)
