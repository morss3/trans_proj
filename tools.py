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
