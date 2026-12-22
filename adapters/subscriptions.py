"""Команды подписок, общие для Telegram и ВК."""

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal

from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, Field

import db
from contract import Platform, TransportType
from db import add_subscription, list_subscriptions, normalize_transport, remove_subscription
from journeys import describe_legs, plan_commute, plan_day_trips, store_journey, subscription_window
from settings import create_opencode_model
from subscription_days import MOSCOW, TRIP_TIME_PROMPT, describe_subscription

logger = logging.getLogger(__name__)

DAY_LABELS = ("Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс")
TRANSPORT_LABELS = {"bus": "автобус", "tram": "трамвай", "trolleybus": "троллейбус"}
SETUP_PROMPT = (
    "Опиши регулярные поездки. Укажи номер и вид транспорта или улицы и остановки отправления и назначения. "
    "Добавь дни недели, время и виды транспорта, которые хочешь исключить."
)


class ExtractedTrip(BaseModel):
    route: int | None = Field(default=None, gt=0, lt=2**63)
    transport: Literal["bus", "tram", "trolleybus"] | None = None
    weekdays: list[int] | None = Field(
        default=None,
        description="Дни недели, явно указанные пассажиром: 0=пн, ..., 6=вс",
    )
    time_from: str | None = None
    time_to: str | None = None
    origin: str | None = Field(default=None, max_length=160)
    destination: str | None = Field(default=None, max_length=160)


class TripExtraction(BaseModel):
    trips: list[ExtractedTrip] = Field(default_factory=list)
    excluded_transports: list[TransportType] = Field(default_factory=list)


@dataclass(frozen=True)
class JourneyDraft:
    origin: str
    destination: str
    departure: str
    days_mask: int


@dataclass(frozen=True)
class SubscriptionDraft:
    route: int
    transport: TransportType
    days_mask: int
    time_from: str | None = None
    time_to: str | None = None
    journeys: tuple[JourneyDraft, ...] = ()
    all_day: bool = False

    @classmethod
    def from_state(cls, data: dict):
        fields = dict(data)
        trips = fields.pop("journeys", ())
        return cls(**fields, journeys=tuple(JourneyDraft(**item) for item in trips))


def format_days(days_mask: int) -> str:
    if days_mask == 127:
        return "все дни"
    if days_mask == 31:
        return "пн–пт"
    return ", ".join(
        label for day, label in enumerate(DAY_LABELS) if days_mask & (1 << day)
    )


def format_subscription(
    route: int, transport: str, days_mask: int,
    time_from: str | None = None, time_to: str | None = None,
) -> str:
    window = f" · {time_from}–{time_to}" if time_from and time_to else ""
    return (
        f"{TRANSPORT_LABELS.get(transport, transport).capitalize()} №{route} "
        f"· {format_days(days_mask)}{window}"
    )


def confirmation_decision(text: str) -> bool | None:
    value = text.strip().casefold().rstrip(".!?")
    if value in {"да", "подтверждаю", "сохранить", "да, сохранить"}:
        return True
    if value in {"нет", "не сохранять", "отмена", "отменить"}:
        return False
    return None


def _path_stops(name):
    street, stops = db.get_street_stops(name)
    if stops:
        return street, stops
    return None, db.find_schedule_stops(name) or [name]


def plan_street_trip(trip, weekdays, time_from, time_to, excluded, day):
    origin_street, origins = _path_stops(trip.origin)
    destination_street, destinations = _path_stops(trip.destination)
    window = f" · {time_from}–{time_to} МСК" if time_from else ""
    caption = f"{origin_street or trip.origin} → {destination_street or trip.destination}{window}"
    service = (trip.transport, trip.route) if trip.transport and trip.route else None
    excluded = set(excluded)
    if trip.transport and trip.transport not in excluded:
        excluded |= set(TRANSPORT_LABELS) - {trip.transport}
    all_day = time_from is None and time_to is None or (time_from == "00:00" and time_to == "23:59")
    if all_day:
        trips = plan_day_trips(origins, destinations, day=day, excluded=excluded, service=service)
        if not trips:
            legs = plan_commute(origins, destinations, None, None, day=day,
                                excluded=excluded, service=service)
            trips = [legs] if legs else []
    else:
        legs = plan_commute(origins, destinations,
                            time_from, time_to, day=day, excluded=excluded, service=service)
        trips = [legs] if legs else []
    if not trips:
        return [], f"{caption}\nПодходящей поездки по загруженному расписанию с одной пересадкой или без неё не нашёл."

    proposal = []
    lines = []
    for legs in trips:
        lines.append(describe_legs(legs))
        for leg in legs:
            shift = (leg.departure.date() - day).days
            mask = sum(1 << ((weekday + shift) % 7) for weekday in set(weekdays))
            end = max(leg.arrival, leg.departure + timedelta(minutes=1))
            departure = leg.departure.strftime("%H:%M")
            window_from, window_to = (None, None) if all_day else (departure, end.strftime("%H:%M"))
            proposal.append(SubscriptionDraft(
                leg.route, leg.transport, mask, window_from, window_to,
                (JourneyDraft(leg.origin, leg.destination, departure, mask),),
                all_day,
            ))
    return proposal, f"{caption}\n" + "\n".join(lines)


def prepare_personal_setup(text: str) -> tuple[list[SubscriptionDraft] | None, str]:
    """Разбирает поездки и возвращает предложение без записи в базу."""
    try:
        model = create_opencode_model().with_structured_output(
            TripExtraction, method="json_mode"
        )
        extracted: TripExtraction = model.invoke(
            [
                SystemMessage(
                    content=(
                        "Извлеки из текста список регулярных поездок пассажира. "
                        "Для каждой поездки укажи явно названный номер маршрута, "
                        "вид транспорта (bus, tram или trolleybus) и дни недели "
                        "целыми числами: понедельник=0, ..., воскресенье=6. "
                        "Понимай формулировки вроде «по будням» как дни 0..4, "
                        "а названные дни перечисляй точно. Не угадывай отсутствующие "
                        "маршрут, транспорт или дни: для них верни null. Не считай "
                        "все дни значением по умолчанию. Если пассажир назвал улицы или остановки, "
                        "перенеси их названия в origin и destination. Если явно описано возвращение домой, "
                        "добавь обратную поездку с переставленными улицами и временем возвращения. "
                        "Если возвращение относится к тем же дням работы, используй те же дни. "
                        "«Не люблю трамваи» и «без трамваев» означают исключение tram в excluded_transports, "
                        "а не предпочтение tram в transport. Не создавай поездки для дней, когда пассажир остаётся дома. "
                        "Верни JSON-объект с ключом trips и массивом объектов с полями "
                        "route, transport, weekdays, time_from, time_to, origin, destination. "
                        "Ключ excluded_transports содержит явно исключённые виды транспорта."
                        + TRIP_TIME_PROMPT
                    )
                ),
                HumanMessage(content=text),
            ]
        )
    except Exception as error:
        logger.warning("SUBSCRIPTION_PARSE_ERROR | %s", type(error).__name__)
        return None, "Не получилось разобрать поездки. " + SETUP_PROMPT

    if not extracted.trips:
        return None, "Не нашёл поездок. " + SETUP_PROMPT

    candidates = []
    trip_messages = []
    unplanned = False
    day = datetime.now(MOSCOW).date()
    for trip in extracted.trips:
        if not trip.weekdays or not ((trip.origin and trip.destination) or (trip.route and trip.transport)):
            return None, "Не хватает данных. " + SETUP_PROMPT
        if any(day < 0 or day > 6 for day in trip.weekdays):
            return None, "Не получилось определить дни недели. Перечисли дни словами."
        try:
            time_from, time_to = db.validate_time_window(trip.time_from, trip.time_to)
        except ValueError:
            return None, "Не получилось определить окно поездки. Укажи время в формате ЧЧ:ММ."
        if trip.route and trip.transport in extracted.excluded_transports:
            return None, f"Маршрут №{trip.route} относится к исключённому виду транспорта."
        if trip.route and not trip.transport:
            return None, f"Укажи вид транспорта для маршрута №{trip.route}."
        if trip.origin and trip.destination:
            found, message = plan_street_trip(trip, trip.weekdays, time_from, time_to, extracted.excluded_transports, day)
            candidates.extend(found)
            trip_messages.append(message)
            unplanned |= not found
            continue
        if trip.route not in db.list_schedule_routes(trip.transport, limit=-1):
            return None, (
                f"Маршрут №{trip.route} ({TRANSPORT_LABELS[trip.transport]}) "
                "не найден в расписании. Проверь номер и повтори настройку."
            )
        mask = sum(1 << weekday for weekday in set(trip.weekdays))
        candidates.append(SubscriptionDraft(trip.route, trip.transport, mask, time_from, time_to))

    introduction = ""
    if trip_messages:
        excluded_modes = ", ".join(TRANSPORT_LABELS[mode] for mode in dict.fromkeys(extracted.excluded_transports))
        filter_note = f"Исключила транспорт: {excluded_modes}.\n\n" if excluded_modes else ""
        introduction = filter_note + "\n\n".join(trip_messages) + "\n\n"
    if unplanned and not candidates:
        return None, introduction + "Уточни остановки или попробуй другое время отправления."
    if unplanned:
        introduction += "Могу сохранить найденную часть. Остальные поездки можно уточнить отдельно.\n\n"

    drafts: dict[tuple[int, TransportType], SubscriptionDraft] = {}
    for item in candidates:
        key = (item.route, item.transport)
        current = drafts.get(key)
        if current and (current.time_from, current.time_to) != (item.time_from, item.time_to):
            return None, introduction + f"Для уведомлений по маршруту №{item.route} выбери одно окно поездок."
        days_mask = item.days_mask | (current.days_mask if current else 0)
        trips = (current.journeys if current else ()) + item.journeys
        drafts[key] = SubscriptionDraft(
            item.route, item.transport, days_mask, item.time_from, item.time_to, trips,
            item.all_day or (current.all_day if current else False),
        )

    proposal = list(drafts.values())
    summary = "\n".join(
        f"• {format_subscription(item.route, item.transport, item.days_mask, item.time_from, item.time_to)}"
        for item in proposal
    )
    heading = "Поездки и подписки на уведомления" if any(item.journeys for item in proposal) else "Понял так"
    return proposal, f"{introduction}{heading}:\n{summary}\n\nСохранить? Ответь «да» или «нет»."


def save_personal_setup(
    user_id: str, platform: Platform, proposal: list[SubscriptionDraft]
) -> bool:
    """Записывает подтверждённые поездки и подписки вместе."""
    existing = {
        (item.route, item.transport): item
        for item in db.list_subscriptions(user_id, platform)
    }
    updates = []
    for item in proposal:
        days_mask, time_from, time_to = item.days_mask, item.time_from, item.time_to
        if item.journeys:
            current = existing.get((item.route, item.transport))
            if item.all_day:
                time_from, time_to = None, None
            else:
                time_from, time_to = subscription_window(
                    user_id, platform, item.route, item.transport,
                    current, (time_from, time_to),
                )
            if current is not None:
                days_mask |= current.days_mask
        updates.append((item.route, item.transport, days_mask, time_from, time_to))
    journeys = {}
    for item in proposal:
        for trip in item.journeys:
            key = (item.transport, item.route, trip.origin, trip.destination, trip.departure)
            journeys[key] = journeys.get(key, 0) | trip.days_mask
    with db.get_conn() as connection:
        db.write_subscription_days(connection, user_id, platform, updates)
        for key, days_mask in journeys.items():
            store_journey(connection, user_id, platform, *key, days_mask=days_mask, exact_departure=True)
    return bool(journeys)


def subscription_reply(command: str, user_id: str, platform: Platform) -> str:
    action, *args = command.split()
    action = action.partition("@")[0].lower()
    if action == "/my_subscriptions":
        subscriptions = list_subscriptions(user_id, platform)
        return "\n".join(
            describe_subscription(item)
            for item in subscriptions
        ) or "Подписок пока нет."

    subscribe = action == "/subscribe"
    usage = "Формат: /subscribe 5 или /subscribe 5 tram" if subscribe else "Формат: /unsubscribe 5"
    if not args or len(args) > (2 if subscribe else 1):
        return usage
    try:
        route = int(args[0])
    except ValueError:
        return usage
    if not 0 < route < 2**63:
        return usage

    if not subscribe:
        return "Подписка удалена." if remove_subscription(user_id, platform, route) else "Подписка не найдена."

    transport = normalize_transport(args[1]) if len(args) == 2 else "bus"
    try:
        added = add_subscription(user_id, platform, route, transport)
    except ValueError:
        return "Выбери тип транспорта: bus, tram или trolleybus."
    return "Добавлено ✅" if added else "Уже подписаны."
