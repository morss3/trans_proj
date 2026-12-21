"""Разбивает расписание на страницы схемы для экранов пассажира."""

from dataclasses import dataclass
from textwrap import shorten

import db
from contract import TransportType

STOPS_PER_PAGE = 6


@dataclass(frozen=True)
class DiagramStop:
    name: str
    time: str
    marker: str


@dataclass(frozen=True)
class Page[T]:
    items: list[T]
    number: int
    count: int

    def caption(self) -> str:
        return f" · {self.number + 1}/{self.count}" if self.count > 1 else ""

    def navigation(self) -> list[tuple[str, int]]:
        return _navigation(self.number, self.count)


def paginate[T](items: list[T], page: int, size: int) -> Page[T]:
    """Ограничивает номер страницы и возвращает видимые элементы."""
    count = max(1, (len(items) + size - 1) // size)
    page = min(max(0, page), count - 1)
    return Page(items[page * size:(page + 1) * size], page, count)


def _navigation(page: int, count: int) -> list[tuple[str, int]]:
    buttons = []
    if page > 0:
        buttons.append(("‹ Назад", page - 1))
    if page + 1 < count:
        buttons.append(("Дальше ›", page + 1))
    return buttons


@dataclass(frozen=True)
class Diagram:
    stops: list[DiagramStop]
    page: int
    page_count: int

    def navigation(self) -> list[tuple[str, int]]:
        return _navigation(self.page, self.page_count)


def load_diagram(
    route: int, transport: TransportType, *, page: int = 0, start_time: str | None = None,
) -> Diagram:
    """Показывает остановки одного рейса, даже если у маршрута несколько отправлений."""
    if start_time is None:
        departures = db.get_departures(route, transport)
        start_time = departures[0] if departures else ""
    schedule = db.get_schedule(route, transport, start_time=start_time)
    visible = paginate(schedule, page, STOPS_PER_PAGE)

    stops = []
    for index, stop in enumerate(visible.items, start=visible.number * STOPS_PER_PAGE):
        if index == 0:
            marker = "●"
        elif index == len(schedule) - 1:
            marker = "■"
        else:
            marker = "├"
        stops.append(
            DiagramStop(
                name=shorten(stop["stop"], width=120, placeholder="…"),
                time=shorten(stop["time"], width=32, placeholder="…"),
                marker=marker,
            )
        )
    return Diagram(stops, visible.number, visible.count)
