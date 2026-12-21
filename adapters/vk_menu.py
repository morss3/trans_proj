"""Кнопки пассажирского меню ВК."""

from typing import Literal

from pydantic import BaseModel, Field
from vkbottle import Keyboard, Text

import db
from adapters.passenger import TRANSPORT_LABELS
from adapters.route_diagram import load_diagram, paginate
from contract import TransportType

Section = Literal["route_delay", "schedule", "subscribe", "unsubscribe"]
ActionName = Literal[
    "home", "delays", "route_delay", "schedule", "subscriptions",
    "subscribe", "unsubscribe", "question", "rate", "setup", "trips",
]
SECTION_TITLES: dict[Section, str] = {
    "route_delay": "🚦 Задержки на маршруте",
    "schedule": "🕒 Расписание",
    "subscribe": "🔔 Подписка на маршрут",
    "unsubscribe": "🔕 Удаление подписки",
}


class Action(BaseModel):
    name: ActionName
    transport: TransportType | None = None
    route: int | None = Field(default=None, gt=0, lt=2**63)
    dialog_id: int | None = Field(default=None, gt=0, lt=2**63)
    score: int | None = Field(default=None, ge=1, le=5)
    page: int = Field(default=0, ge=0, lt=2**31)
    start_time: str | None = Field(default=None, pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")


def button(label: str, name: ActionName, **fields) -> Text:
    return Text(label, payload={"transport_bot": {"name": name, **fields}})


def keyboard(*rows: list[Text]) -> str:
    markup = Keyboard(inline=True)
    for row in rows:
        markup.row()
        for item in row:
            markup.add(item)
    return markup.get_json()


def home_button() -> Text:
    return button("⌂ Главное меню", "home")


def home() -> str:
    return keyboard(
        [button("🚦 Задержки", "delays"), button("🕒 Расписание", "schedule")],
        [button("🔔 Мои подписки", "subscriptions"), button("💬 Задать вопрос", "question")],
        [button("🧭 Мои поездки", "trips")],
    )


def choose_transport(action: Section) -> str:
    return keyboard(
        *[[button(label, action, transport=transport)] for transport, label in TRANSPORT_LABELS.items()],
        [home_button()],
    )


def choose_route(action: Section, transport: TransportType, *, page: int = 0) -> tuple[str, str]:
    routes = paginate(db.list_schedule_routes(transport, limit=-1), page, 6)
    choices = [button(f"№{route}", action, transport=transport, route=route) for route in routes.items]
    rows = [choices[index:index + 3] for index in range(0, len(choices), 3)]
    if routes.count > 1:
        rows.append([button(label, action, transport=transport, page=number)
                     for label, number in routes.navigation()])
    prompt = "Выбери номер маршрута или отправь его сообщением." if choices else "Отправь номер маршрута сообщением."
    text = f"{TRANSPORT_LABELS[transport]}{routes.caption()}\n\n{prompt}"
    return text, keyboard(*rows, [button("‹ Вид транспорта", action), home_button()])


def schedule_diagram(
    transport: TransportType, route: int, *, page: int = 0, start_time: str | None = None,
) -> tuple[str, str]:
    back = [button("‹ Выбрать маршрут", "schedule", transport=transport), home_button()]
    departures = db.get_departures(route, transport)
    if start_time is None and len(departures) > 1:
        choices = paginate(departures, page, 6)
        buttons = [button(time, "schedule", transport=transport, route=route, start_time=time)
                   for time in choices.items]
        rows = [buttons[index:index + 3] for index in range(0, len(buttons), 3)]
        if choices.count > 1:
            rows.append([button(label, "schedule", transport=transport, route=route, page=number)
                         for label, number in choices.navigation()])
        title = f"🕒 Расписание\n{TRANSPORT_LABELS[transport]} №{route}"
        return f"{title}\n\nВыбери отправление{choices.caption()}.", keyboard(*rows, back)

    start_time = start_time if start_time is not None else (departures[0] if departures else "")
    diagram = load_diagram(route, transport, page=page, start_time=start_time)
    title = f"🕒 Схема маршрута\n{TRANSPORT_LABELS[transport]} №{route}"
    if not diagram.stops:
        return f"{title}\n\nРасписания этого маршрута пока нет в базе.", keyboard(back)
    if start_time:
        title += f"\nРейс в {start_time}"

    lines = [f"{stop.marker} {stop.time} · {stop.name}" for stop in diagram.stops]
    rows = []
    if diagram.page_count > 1:
        rows.append([
            button(label, "schedule", transport=transport, route=route, page=number, start_time=start_time or None)
            for label, number in diagram.navigation()
        ])
    if len(departures) > 1:
        rows.append([button("‹ Другой рейс", "schedule", transport=transport, route=route)])
    rows.append(back)

    heading = "Остановки по расписанию"
    if diagram.page_count > 1:
        heading += f" · {diagram.page + 1}/{diagram.page_count}"
    text = "\n".join([title, "", heading, *lines])
    return text, keyboard(*rows)


def subscriptions() -> str:
    return keyboard(
        [button("＋ Добавить", "subscribe"), button("Убрать", "unsubscribe")],
        [home_button()],
    )


def rating(dialog_id: int) -> str:
    return keyboard(
        [button(str(score), "rate", dialog_id=dialog_id, score=score) for score in range(1, 6)],
        [home_button()],
    )
