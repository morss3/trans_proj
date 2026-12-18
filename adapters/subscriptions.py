"""Команды подписок, общие для Telegram и ВК."""

import logging
from dataclasses import dataclass
from typing import Literal

from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, Field

import db
from contract import Platform, TransportType
from db import add_subscription, list_subscriptions, normalize_transport, remove_subscription
from settings import create_opencode_model
from subscription_days import TRIP_TIME_PROMPT, describe_subscription

logger = logging.getLogger(__name__)

DAY_LABELS = ("Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс")
TRANSPORT_LABELS = {"bus": "автобус", "tram": "трамвай", "trolleybus": "троллейбус"}


class ExtractedTrip(BaseModel):
    route: int | None = Field(default=None, gt=0, lt=2**63)
    transport: Literal["bus", "tram", "trolleybus"] | None = None
    weekdays: list[int] | None = Field(
        default=None,
        description="Дни недели, явно указанные пассажиром: 0=пн, ..., 6=вс",
    )
    time_from: str | None = None
    time_to: str | None = None


class TripExtraction(BaseModel):
    trips: list[ExtractedTrip] = Field(default_factory=list)


@dataclass(frozen=True)
class SubscriptionDraft:
    route: int
    transport: TransportType
    days_mask: int
    time_from: str | None = None
    time_to: str | None = None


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
                        "все дни значением по умолчанию. Верни только поездки, "
                        "которые пользователь описал. Верни JSON-объект с ключом "
                        "trips и массивом объектов с полями route, transport, weekdays, time_from, time_to."
                        + TRIP_TIME_PROMPT
                    )
                ),
                HumanMessage(content=text),
            ]
        )
    except Exception as error:
        logger.warning("SUBSCRIPTION_PARSE_ERROR | %s", type(error).__name__)
        return None, "Не получилось разобрать поездки. Повтори описание, указав маршрут, транспорт и дни недели."

    if not extracted.trips:
        return None, "Не нашёл поездок. Опиши маршрут, транспорт и дни недели."

    drafts: dict[tuple[int, TransportType], SubscriptionDraft] = {}
    for trip in extracted.trips:
        if trip.route is None or trip.transport is None or not trip.weekdays:
            return None, "Не хватает данных. Укажи для каждой поездки маршрут, транспорт и дни недели."
        if any(day < 0 or day > 6 for day in trip.weekdays):
            return None, "Не получилось определить дни недели. Перечисли дни словами."
        routes = db.list_schedule_routes(trip.transport, limit=-1)
        if trip.route not in routes:
            return None, (
                f"Маршрут №{trip.route} ({TRANSPORT_LABELS[trip.transport]}) "
                "не найден в расписании. Проверь номер и повтори настройку."
            )
        key = (trip.route, trip.transport)
        try:
            time_from, time_to = db.validate_time_window(trip.time_from, trip.time_to)
        except ValueError:
            return None, "Не получилось определить окно поездки. Укажи время в формате ЧЧ:ММ."
        current = drafts.get(key)
        if current and (current.time_from, current.time_to) != (time_from, time_to):
            return None, "Для одного маршрута укажи одно окно поездок."
        days_mask = current.days_mask if current else 0
        for day in trip.weekdays:
            days_mask |= 1 << day
        drafts[key] = SubscriptionDraft(trip.route, trip.transport, days_mask, time_from, time_to)

    proposal = list(drafts.values())
    summary = "\n".join(
        f"• {format_subscription(item.route, item.transport, item.days_mask, item.time_from, item.time_to)}"
        for item in proposal
    )
    return proposal, f"Понял так:\n{summary}\n\nСохранить? Ответь «да» или «нет»."


def save_personal_setup(
    user_id: str, platform: Platform, proposal: list[SubscriptionDraft]
) -> None:
    """Сохраняет подтверждённые предпочтения, заменяя дни существующих подписок."""
    for item in proposal:
        db.set_subscription_days(
            user_id, platform, item.route, item.transport, item.days_mask,
            time_from=item.time_from, time_to=item.time_to,
        )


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
