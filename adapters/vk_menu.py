"""Кнопки пассажирского меню ВК."""

from typing import Literal

from pydantic import BaseModel, Field
from vkbottle import Keyboard, Text

from adapters.passenger import TRANSPORT_LABELS
from adapters.route_diagram import load_diagram
from contract import TransportType

Section = Literal["route_delay", "schedule", "subscribe", "unsubscribe"]
ActionName = Literal[
    "home", "delays", "route_delay", "schedule", "subscriptions",
    "subscribe", "unsubscribe", "question", "rate", "setup",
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
    )


def choose_transport(action: Section) -> str:
    return keyboard(
        *[[button(label, action, transport=transport)] for transport, label in TRANSPORT_LABELS.items()],
        [home_button()],
    )


def choose_route(action: Section, transport: TransportType, routes: list[int]) -> str:
    choices = [button(f"№{route}", action, transport=transport, route=route) for route in routes]
    rows = [choices[index:index + 3] for index in range(0, len(choices), 3)]
    return keyboard(*rows, [button("‹ Вид транспорта", action), home_button()])


def schedule_diagram(
    transport: TransportType, route: int, *, page: int = 0
) -> tuple[str, str]:
    diagram = load_diagram(route, transport, page=page)
    title = f"🕒 Схема маршрута\n{TRANSPORT_LABELS[transport]} №{route}"
    back = [button("‹ Выбрать маршрут", "schedule", transport=transport), home_button()]
    if not diagram.stops:
        return f"{title}\n\nРасписания этого маршрута пока нет в базе.", keyboard(back)

    lines = [f"{stop.marker} {stop.time} · {stop.name}" for stop in diagram.stops]
    rows = []
    if diagram.page_count > 1:
        rows.append([
            button(label, "schedule", transport=transport, route=route, page=number)
            for label, number in diagram.navigation()
        ])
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
