"""Экраны и кнопки пассажирского меню Telegram."""

from dataclasses import dataclass
from html import escape
from textwrap import shorten
from typing import Literal

from aiogram.filters.callback_data import CallbackData
from aiogram.types import BotCommand, InlineKeyboardButton, InlineKeyboardMarkup
from pydantic import Field

import db
from adapters.passenger import TRANSPORT_LABELS as TRANSPORT
from adapters.route_diagram import load_diagram, paginate
from adapters.subscriptions import format_days
from contract import Incident, TransportType
from subscription_days import describe_subscription

RouteAction = Literal["route_delay", "schedule", "subscribe"]

ROUTE_TITLES: dict[RouteAction, str] = {
    "route_delay": "🚦 Задержки на маршруте",
    "schedule": "🕒 Расписание",
    "subscribe": "🔔 Подписка на маршрут",
}
COMMANDS = [
    BotCommand(command="menu", description="Главное меню"),
    BotCommand(command="delays", description="Активные задержки"),
    BotCommand(command="schedule", description="Расписание маршрута"),
    BotCommand(command="subscribe", description="Подписаться на маршрут"),
    BotCommand(command="setup", description="Настроить поездки и дни уведомлений"),
    BotCommand(command="my_subscriptions", description="Мои подписки"),
    BotCommand(command="trip", description="Сохранить поездку для подбора объезда"),
    BotCommand(command="trips", description="Список сохранённых поездок"),
    BotCommand(command="trip_remove", description="Удалить сохранённую поездку"),
    BotCommand(command="status", description="Статус моих сообщений диспетчеру"),
    BotCommand(command="help", description="Что умеет бот"),
]


class Menu(CallbackData, prefix="mt"):
    action: Literal[
        "home", "delays", "route_delay", "schedule", "subscribe", "subscriptions", "question", "trips"
    ]


class Route(CallbackData, prefix="rt"):
    action: RouteAction
    transport: TransportType
    route: int | None = Field(default=None, gt=0, lt=2**63)


class RoutePage(CallbackData, prefix="rp"):
    action: RouteAction
    transport: TransportType
    page: int = Field(ge=0, lt=2**31)


class ScheduleDiagram(CallbackData, prefix="sd"):
    transport: TransportType
    route: int = Field(gt=0, lt=2**63)
    page: int = Field(default=0, ge=0, lt=2**31)
    # Совместимость с кнопками в ранее отправленных схемах.
    legacy_stop: int | None = Field(default=None, ge=0, lt=2**31)


class DeparturePage(CallbackData, prefix="dp"):
    transport: TransportType
    route: int = Field(gt=0, lt=2**63)
    page: int = Field(ge=0, lt=2**31)


class ScheduleTrip(CallbackData, prefix="st"):
    transport: TransportType
    route: int = Field(gt=0, lt=2**63)
    # Двоеточие зарезервировано как разделитель в callback_data Telegram.
    clock: str = Field(pattern=r"^(?:[01][0-9]|2[0-3])[0-5][0-9]$")
    page: int = Field(default=0, ge=0, lt=2**31)

    @property
    def start_time(self) -> str:
        return f"{self.clock[:2]}:{self.clock[2:]}"


class SubscriptionPage(CallbackData, prefix="sp"):
    owner: int
    page: int


class RemoveSubscription(CallbackData, prefix="rm"):
    owner: int
    transport: TransportType
    route: int = Field(gt=0, lt=2**63)
    page: int = Field(ge=0)


class Rating(CallbackData, prefix="rate"):
    dialog_id: int = Field(gt=0, lt=2**63)
    score: int = Field(ge=1, le=5)


@dataclass(frozen=True)
class Screen:
    text: str
    keyboard: InlineKeyboardMarkup
    extra_pages: tuple[str, ...] = ()


def button(text: str, action: CallbackData) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=action.pack())


def keyboard(*rows: list[InlineKeyboardButton]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=list(rows))


def home_button() -> InlineKeyboardButton:
    return button("⌂ Главное меню", Menu(action="home"))


def rating_keyboard(dialog_id: int) -> InlineKeyboardMarkup:
    return keyboard(
        [button(str(score), Rating(dialog_id=dialog_id, score=score)) for score in range(1, 6)],
        [home_button()],
    )


def home(*, setup_prompt: bool = False) -> Screen:
    setup_note = "\n\nРасскажи о регулярных поездках командой /setup." if setup_prompt else ""
    return Screen(
        "<b>🚌 Транспортный бот</b>\n\n"
        "Выбери действие или напиши вопрос о транспорте." + setup_note,
        keyboard(
            [
                button("🚦 Задержки", Menu(action="delays")),
                button("🕒 Расписание", Menu(action="schedule")),
            ],
            [
                button("🔔 Мои подписки", Menu(action="subscriptions")),
                button("💬 Задать вопрос", Menu(action="question")),
            ],
            [button("🧭 Мои поездки", Menu(action="trips"))],
        ),
    )


def question() -> Screen:
    return Screen(
        "<b>💬 Задай вопрос о транспорте</b>\n\n"
        "Напиши его обычным сообщением, например:\n"
        "• «Почему трамвай 5 стоит?»\n"
        "• «Во сколько автобус 10?»\n"
        "• «Вижу ДТП на Чистопольской»\n\n"
        "Статус своих сообщений диспетчеру можно посмотреть через /status.",
        keyboard([home_button()]),
    )


def help_screen() -> Screen:
    return Screen(
        "<b>ℹ️ Что умеет бот</b>\n\n"
        "🚦 <b>Задержки</b> — активные инциденты в городе или на выбранном маршруте.\n"
        "🕒 <b>Расписание</b> — остановки и время из базы.\n"
        "🔔 <b>Мои подписки</b> — добавление и удаление уведомлений по маршрутам.\n"
        "🧭 <b>Мои поездки</b> — сохранённые поездки и объезд при перекрытии участка.\n\n"
        "Можно также просто написать вопрос или сообщить о происшествии. "
        "Команда /menu вернёт в главное меню.",
        home().keyboard,
    )


def choose_transport(action: RouteAction) -> Screen:
    return Screen(
        f"<b>{ROUTE_TITLES[action]}</b>\n\nВыбери вид транспорта.",
        keyboard(
            *[[button(label, Route(action=action, transport=transport))]
              for transport, label in TRANSPORT.items()],
            [home_button()],
        ),
    )


def choose_route(action: RouteAction, transport: TransportType, *, page: int = 0) -> Screen:
    routes = paginate(db.list_schedule_routes(transport, limit=-1), page, 9)
    buttons = [
        button(f"№{route}", Route(action=action, transport=transport, route=route))
        for route in routes.items
    ]
    rows = [buttons[index:index + 3] for index in range(0, len(buttons), 3)]
    if routes.count > 1:
        rows.append([button(label, RoutePage(action=action, transport=transport, page=number))
                     for label, number in routes.navigation()])
    prompt = (
        "Выбери номер кнопкой или отправь его сообщением."
        if buttons else "Отправь номер маршрута сообщением."
    )
    return Screen(
        f"<b>{ROUTE_TITLES[action]}</b>\n{TRANSPORT[transport]}{routes.caption()}\n\n{prompt}",
        keyboard(*rows, [button("‹ Вид транспорта", Menu(action=action)), home_button()]),
    )


def list_screen(title: str, lines: list[str], markup: InlineKeyboardMarkup) -> Screen:
    pages = [title + "\n"]
    for line in lines:
        if len(pages[-1]) + len(line) > 3500:
            pages.append(title + "\n")
        pages[-1] += "\n" + line
    return Screen(pages[0], markup, tuple(pages[1:]))


def incident_line(incident: Incident) -> str:
    reason = escape(shorten(incident.reason, width=260, placeholder="…"))
    return f"<b>{TRANSPORT[incident.transport]} №{incident.route}</b>\n{reason}\n"


def delays() -> Screen:
    incidents = db.get_all_active_incidents()
    lines = [incident_line(incident) for incident in incidents]
    return list_screen(
        "<b>🚦 Задержки в городе</b>",
        lines or ["В оперативном реестре сейчас нет активных задержек."],
        keyboard([button("Проверить маршрут", Menu(action="route_delay"))], [home_button()]),
    )


def schedule_diagram(
    transport: TransportType, route: int, *, page: int = 0, start_time: str | None = None,
) -> Screen:
    back = [button("‹ Выбрать маршрут", Route(action="schedule", transport=transport)), home_button()]
    departures = db.get_departures(route, transport)
    if start_time is None and len(departures) > 1:
        choices = paginate(departures, page, 9)
        buttons = [button(time, ScheduleTrip(transport=transport, route=route, clock=time.replace(":", "")))
                   for time in choices.items]
        rows = [buttons[index:index + 3] for index in range(0, len(buttons), 3)]
        if choices.count > 1:
            rows.append([button(label, DeparturePage(transport=transport, route=route, page=number))
                         for label, number in choices.navigation()])
        title = f"<b>🕒 Расписание</b>\n{TRANSPORT[transport]} №{route}"
        return Screen(f"{title}\n\nВыбери отправление{choices.caption()}.", keyboard(*rows, back))

    start_time = start_time if start_time is not None else (departures[0] if departures else "")
    diagram = load_diagram(route, transport, page=page, start_time=start_time)
    title = f"<b>🕒 Схема маршрута</b>\n{TRANSPORT[transport]} №{route}"
    if not diagram.stops:
        return Screen(f"{title}\n\nРасписания этого маршрута пока нет в базе.", keyboard(back))
    if start_time:
        title += f"\nРейс в {start_time}"

    lines = [f"{stop.marker} {escape(stop.time)} · {escape(stop.name)}" for stop in diagram.stops]
    rows = []
    if diagram.page_count > 1:
        rows.append([
            button(label, ScheduleTrip(transport=transport, route=route, clock=start_time.replace(":", ""), page=number)
                   if start_time else ScheduleDiagram(transport=transport, route=route, page=number))
            for label, number in diagram.navigation()
        ])
    if len(departures) > 1:
        rows.append([button("‹ Другой рейс", Route(action="schedule", transport=transport, route=route))])
    rows.append(back)

    heading = "Остановки по расписанию"
    if diagram.page_count > 1:
        heading += f" · {diagram.page + 1}/{diagram.page_count}"
    text = "\n".join([title, "", heading, *lines])
    return Screen(text, keyboard(*rows))


def route_result(action: RouteAction, transport: TransportType, route: int, user_id: int) -> Screen:
    if action == "schedule":
        return schedule_diagram(transport, route)

    title = f"<b>{ROUTE_TITLES[action]}</b>\n{TRANSPORT[transport]} №{route}"
    rows = [[button("‹ Выбрать маршрут", Route(action=action, transport=transport)), home_button()]]

    if action == "subscribe":
        added = db.add_subscription(str(user_id), "telegram", route, transport)
        text = (
            "Подписка добавлена. При новом инциденте на этом маршруте придёт уведомление."
            if added else "Подписка на этот маршрут уже есть."
        )
        rows.insert(0, [button("🔔 Мои подписки", Menu(action="subscriptions"))])
        return list_screen(title, [text], keyboard(*rows))

    incidents = db.get_active_incidents(route, transport)
    lines = [escape(shorten(incident.reason, width=260, placeholder="…")) for incident in incidents]
    return list_screen(title, lines or ["На маршруте сейчас нет активных задержек."], keyboard(*rows))


def subscriptions(user_id: int, page: int = 0, notice: str = "") -> Screen:
    entries = db.list_subscriptions(str(user_id), "telegram")
    page_size = 6
    last_page = max(0, (len(entries) - 1) // page_size)
    page = max(0, min(page, last_page))
    visible = entries[page * page_size:(page + 1) * page_size]

    text = "<b>🔔 Мои подписки</b>\n\n"
    if notice:
        text += notice + "\n\n"
    text += "Нажми «Убрать» рядом с нужным маршрутом." if visible else "Подписок пока нет."
    rows = [
        [button(
            f"Убрать · {describe_subscription(item)}",
            RemoveSubscription(owner=user_id, transport=item.transport, route=item.route, page=page),
        )]
        for item in visible
    ]
    if last_page:
        text += f"\nСтраница {page + 1} из {last_page + 1}"
        navigation = []
        if page:
            navigation.append(button("‹ Назад", SubscriptionPage(owner=user_id, page=page - 1)))
        if page < last_page:
            navigation.append(button("Дальше ›", SubscriptionPage(owner=user_id, page=page + 1)))
        rows.append(navigation)
    rows.extend([[button("＋ Добавить подписку", Menu(action="subscribe"))], [home_button()]])
    return Screen(text, keyboard(*rows))
