"""Подписки по дням недели, датам и времени поездок."""

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import db
from contract import Incident, Subscription

DAY_NAMES = ("пн", "вт", "ср", "чт", "пт", "сб", "вс")
LABELS = {"bus": "Автобус", "tram": "Трамвай", "trolleybus": "Троллейбус"}
MOSCOW = ZoneInfo("Europe/Moscow")
TRIP_TIME_PROMPT = """
Для окна поездки верни time_from и time_to в формате ЧЧ:ММ по Москве.
Явный диапазон переноси как есть, включая диапазоны через полночь.
«После 18:00» без верхней границы = 18:00–23:59, «до 10:00» без нижней = 00:00–10:00.
Для одного времени рассчитай окно ±30 минут: «в 8 вечера» = 19:30–20:30,
«утром в 8» = 07:30–08:30. Без уточнения часа «утром» = 07:00–10:00,
«днём» = 12:00–16:00, «вечером» = 18:00–22:00.
«Весь день», «целый день», «в любое время» = оба поля null.
Время относится к конкретной поездке. Не копируй его в другие маршруты из того же сообщения.
Если для поездки время не указано, оба поля null. Не принимай время происшествия за время поездки.
"""


def describe(
    route: int, transport: str, mask: int, dates: list[str],
    time_from: str | None = None, time_to: str | None = None,
) -> str:
    """Показывает пассажиру дни, даты и окно поездок."""
    if mask == 127:
        when = ["каждый день"]
    else:
        when = [name for index, name in enumerate(DAY_NAMES) if mask & (1 << index)]
    when.extend(date.fromisoformat(value).strftime("%d.%m.%Y") for value in sorted(dates))
    window = f" в {time_from}–{time_to}" if time_from and time_to else ""
    return f"{LABELS[transport]} №{route}: {', '.join(when) or 'даты не заданы'}{window}"


def describe_subscription(item: Subscription) -> str:
    """Формирует подпись для сохранённой подписки."""
    return describe(item.route, item.transport, item.days_mask, item.dates, item.time_from, item.time_to)


def save_subscription(
    user_id: str,
    platform: str,
    route: int,
    transport: str,
    days_mask: int,
    dates: list[str],
    *, time_from: str | None = None, time_to: str | None = None,
) -> None:
    """Сохраняет график поездок пассажира."""
    normalized_dates = sorted({date.fromisoformat(value).isoformat() for value in dates})
    db.add_subscription(user_id, platform, route, transport, days_mask, normalized_dates,
                        time_from=time_from, time_to=time_to)


def _travels_on(item: Subscription, on: date) -> bool:
    return bool(item.days_mask & (1 << on.weekday())) or on.isoformat() in item.dates


def _moscow(value: datetime) -> datetime:
    return value.replace(tzinfo=MOSCOW) if value.tzinfo is None else value.astimezone(MOSCOW)


def _intersects_window(item: Subscription, day: date, incident: Incident, now: datetime) -> bool:
    start = datetime.combine(day, time.fromisoformat(item.time_from), MOSCOW)
    end = datetime.combine(day, time.fromisoformat(item.time_to), MOSCOW)
    if end < start:
        end += timedelta(days=1)
    incident_start = _moscow(incident.start_time)
    if incident_start > end:
        return False
    if incident.status == "active":
        return True
    finish = incident.resolved_at or incident.expected_end_time or incident_start
    return max(incident_start, min(now, _moscow(finish))) >= start


def get_subscribers_today(
    route: int, transport: str, on: date | None = None, *,
    incident: Incident | None = None, now: datetime | None = None,
) -> list[Subscription]:
    """Подбирает получателей по московской дате и интервалу инцидента."""
    now = _moscow(now) if now else datetime.now(MOSCOW)
    on = on or now.date()
    result = []
    for subscription in db.get_subscribers_for_route(route, transport):
        if incident is None or not subscription.time_from or not subscription.time_to:
            if _travels_on(subscription, on):
                result.append(subscription)
            continue
        days = [on]
        if subscription.time_from > subscription.time_to and now.time() <= time.fromisoformat(subscription.time_to):
            days.append(on - timedelta(days=1))
        if any(_travels_on(subscription, day) and _intersects_window(subscription, day, incident, now)
               for day in days):
            result.append(subscription)
    return result
