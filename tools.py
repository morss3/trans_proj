"""Инструменты агента для поиска по реестру и базе знаний."""

from langchain_core.tools import tool

import db
from rag import rag_search


@tool
def search_incidents(query: str) -> str:
    """Ищет FAQ и общие справочные сведения в базе знаний."""
    results = rag_search(query, top_k=2, filters={"type": "faq"})
    if not results:
        return "В базе знаний нет информации по этому запросу."
    return "\n".join(
        f"[FAQ: {document['metadata'].get('topic', 'общая информация')}] {document['text']}"
        for document in results
    )


@tool
def get_active_incidents(route: int, transport: str) -> str:
    """Возвращает активные инциденты по номеру маршрута и виду транспорта."""
    incidents = db.get_active_incidents(route, transport)
    if not incidents:
        return f"На маршруте {route} ({transport}) активных задержек нет."
    return "\n".join(
        f"Маршрут {incident.route} ({incident.transport}): {incident.reason}"
        for incident in incidents
    )


@tool
def get_all_active_incidents() -> str:
    """Возвращает все активные инциденты в городе."""
    incidents = db.get_all_active_incidents()
    if not incidents:
        return "В городе нет активных задержек."
    return "\n".join(
        f"Маршрут {incident.route} ({incident.transport}): {incident.reason}"
        for incident in incidents
    )


@tool
def list_schedule_routes(transport: str | None = None) -> str:
    """Возвращает номера маршрутов, для которых в SQLite есть расписание."""
    transport_types = (
        [db.normalize_transport(transport)]
        if transport
        else ["bus", "tram", "trolleybus"]
    )
    labels = {"bus": "автобусы", "tram": "трамваи", "trolleybus": "троллейбусы"}
    sections = []
    for kind in transport_types:
        routes = db.list_schedule_routes(kind, limit=-1)
        if routes:
            numbers = ", ".join(f"№{route}" for route in routes)
            sections.append(f"{labels.get(kind, kind)} — маршруты {numbers}")

    if not sections:
        return "В расписании пока нет доступных маршрутов."
    return "Доступны расписания: " + "; ".join(sections) + "."


@tool
def find_routes_serving_stop(stop_name: str) -> str:
    """Находит маршруты, у которых остановка есть в загруженном расписании."""
    matches = db.list_routes_serving_stop(stop_name)
    if not matches:
        return f"В загруженном расписании не найдены маршруты для остановки «{stop_name}»."

    labels = {"bus": "автобус", "tram": "трамвай", "trolleybus": "троллейбус"}
    routes = ", ".join(
        f"{labels.get(str(match['transport']), match['transport'])} "
        f"№{match['route']} (время в расписании: {match['time']})"
        for match in matches
    )
    return f"Остановка «{matches[0]['stop']}» есть в расписании: {routes}."
