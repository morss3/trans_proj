"""Подписки по дням недели и датам."""

from datetime import date, datetime
from zoneinfo import ZoneInfo

import db
from contract import Subscription

DAY_NAMES = ("пн", "вт", "ср", "чт", "пт", "сб", "вс")
LABELS = {"bus": "Автобус", "tram": "Трамвай", "trolleybus": "Троллейбус"}


def describe(route: int, transport: str, mask: int, dates: list[str]) -> str:
    if mask == 127:
        when = ["каждый день"]
    else:
        when = [name for index, name in enumerate(DAY_NAMES) if mask & (1 << index)]
    when.extend(date.fromisoformat(value).strftime("%d.%m.%Y") for value in sorted(dates))
    return f"{LABELS[transport]} №{route}: {', '.join(when) or 'даты не заданы'}"


def save_subscription(
    user_id: str,
    platform: str,
    route: int,
    transport: str,
    days_mask: int,
    dates: list[str],
) -> None:
    if not 0 <= days_mask <= 127:
        raise ValueError("Маска дней должна быть от 0 до 127")
    normalized_dates = sorted({date.fromisoformat(value).isoformat() for value in dates})
    with db.get_conn() as connection:
        connection.execute(
            "INSERT INTO subscriptions "
            "(user_id, platform, route, transport, days_mask, dates) "
            "VALUES (?, ?, ?, ?, ?, ?) "
            "ON CONFLICT (user_id, platform, route, transport) DO UPDATE SET "
            "days_mask=excluded.days_mask, dates=excluded.dates",
            (
                str(user_id), platform, route, db.normalize_transport(transport),
                days_mask, ",".join(normalized_dates),
            ),
        )


def get_subscribers_today(
    route: int, transport: str, on: date | None = None
) -> list[Subscription]:
    on = on or datetime.now(ZoneInfo("Europe/Moscow")).date()
    with db.get_conn() as connection:
        rows = connection.execute(
            "SELECT * FROM subscriptions WHERE route=? AND transport=? "
            "AND ((days_mask & ?) != 0 OR "
            "instr(',' || dates || ',', ',' || ? || ',') > 0)",
            (
                route,
                db.normalize_transport(transport),
                1 << on.weekday(),
                on.isoformat(),
            ),
        ).fetchall()
    return [db._row_to_subscription(row) for row in rows]
