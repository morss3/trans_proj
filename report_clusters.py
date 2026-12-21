"""Совпадения в пассажирских наблюдениях для проверки диспетчером."""

import json
from collections import defaultdict
from datetime import datetime, timedelta

from rapidfuzz import fuzz

import db

MATCH_WINDOW = timedelta(minutes=90)


class ReviewError(ValueError):
    pass


def evidence(primary, candidate):
    if (primary["platform"], primary["user_id"]) == (candidate["platform"], candidate["user_id"]):
        return None
    street = db._street_key(primary["street"] or "")
    if not street or street != db._street_key(candidate["street"] or ""):
        return None
    elapsed = abs(datetime.fromisoformat(primary["created_at"]) - datetime.fromisoformat(candidate["created_at"]))
    if elapsed > MATCH_WINDOW:
        return None
    reasons = f"Улица: {primary['street']}. Интервал между сообщениями: {int(elapsed.total_seconds() // 60)} мин."
    route_lists = [item["affected_routes"] for item in (primary, candidate)]
    sets = [
        {(route["transport"], route["route"]) for route in (json.loads(value) if isinstance(value, str) else value)}
        for value in route_lists
    ]
    if sets[0] & sets[1]:
        reasons += " В карточках есть общие маршруты."
    if primary["reason"] and candidate["reason"] and fuzz.token_set_ratio(primary["reason"], candidate["reason"]) >= 75:
        reasons += " Похожие описания причины."
    return reasons


def suggestions(proposals):
    by_street = defaultdict(list)
    for item in proposals:
        if item["street"]:
            by_street[db._street_key(item["street"])].append(item)
    return {
        item["id"]: [
            (candidate, why)
            for candidate in by_street[db._street_key(item["street"] or "")]
            if (why := evidence(item, candidate))
        ]
        for item in proposals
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
