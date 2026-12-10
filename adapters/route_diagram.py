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
class Diagram:
    stops: list[DiagramStop]
    page: int
    page_count: int

    def navigation(self) -> list[tuple[str, int]]:
        buttons = []
        if self.page > 0:
            buttons.append(("‹ Назад", self.page - 1))
        if self.page + 1 < self.page_count:
            buttons.append(("Дальше ›", self.page + 1))
        return buttons


def load_diagram(
    route: int, transport: TransportType, *, page: int = 0
) -> Diagram:
    schedule = db.get_schedule(route, transport)
    page_count = max(1, (len(schedule) + STOPS_PER_PAGE - 1) // STOPS_PER_PAGE)

    page = min(max(0, page), page_count - 1)
    start = page * STOPS_PER_PAGE
    stops = []
    for index, stop in enumerate(schedule[start:start + STOPS_PER_PAGE], start=start):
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
    return Diagram(stops, page, page_count)
