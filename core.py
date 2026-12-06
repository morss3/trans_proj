"""Реализации контрактных функций транспортного бота."""

from typing import Any

from agent import vector_store
from contract import AgentResponse, Incident, ParsedEvent, Platform, TransportType
from event_parser import process_event as _impl
from graph import graph
from mocks import (
    mock_confirm_incident,
    mock_create_ticket,
    mock_get_active_incidents,
    mock_resolve_incident,
)
from qdrant_client.http.models import FieldCondition, Filter, MatchValue


def ask(user_id: str, platform: Platform, text: str) -> AgentResponse:
    """Передаёт вопрос агенту и при необходимости создаёт тикет оператору."""
    result = graph.invoke(
        {
            "messages": [("user", text)],
            "user_id": user_id,
            "platform": platform,
            "intent": "faq",
            "route": None,
            "transport": None,
            "tool_result": None,
            "response": None,
            "escalated": False,
            "ticket_id": None,
            "confidence": 0.0,
            "user_dissatisfied": False,
        }
    )
    return AgentResponse(
        text=result["response"] or "",
        escalated=result["escalated"],
        ticket_id=result["ticket_id"],
    )


def process_event(raw_text: str, dispatcher_id: str) -> ParsedEvent:
    """Разбирает текст диспетчера через LLM-парсер."""
    return _impl(raw_text, dispatcher_id)


def confirm_incident(event: ParsedEvent, dispatcher_id: str) -> Incident:
    """Сохраняет подтверждённый инцидент и инициирует уведомление."""
    incident = mock_confirm_incident(event, dispatcher_id)
    notify_subscribers(
        incident.route,
        incident.transport,
        f"Задержка на маршруте {incident.route}: {incident.reason}",
    )
    return incident


def resolve_incident(incident_id: int, dispatcher_id: str) -> Incident:
    """Закрывает инцидент или сообщает, если он не найден."""
    incident = mock_resolve_incident(incident_id, dispatcher_id)
    if incident is None:
        raise ValueError(f"Инцидент с id={incident_id} не найден.")
    return incident


def get_active_incidents(
    route: int, transport: TransportType
) -> list[Incident]:
    """Возвращает активные инциденты для маршрута из мока."""
    return mock_get_active_incidents(route, transport)  # TODO: заменить на SQLite (Человек 4)


def rag_search(
    query: str, top_k: int = 5, filters: dict | None = None
) -> list[dict[str, Any]]:
    """Ищет FAQ и общие сведения в Qdrant с оценкой релевантности."""
    qfilter = None
    if filters:
        qfilter = Filter(
            must=[
                FieldCondition(key=key, match=MatchValue(value=value))
                for key, value in filters.items()
            ]
        )
    docs = vector_store.similarity_search_with_score(
        query, k=top_k, filter=qfilter
    )
    return [
        {"text": document.page_content, "score": float(score), "metadata": document.metadata}
        for document, score in docs
    ]


def get_schedule(route: int, transport: TransportType) -> list[dict]:
    """Возвращает расписание маршрута, когда появится его источник."""
    # TODO: реализовать после подключения базы расписаний.
    return []


def notify_subscribers(
    route: int, transport: TransportType, message: str
) -> int:
    """Заглушка рассылки уведомлений до реализации мессенджеров."""
    # TODO: реализовать в зоне Человека 3.
    print(f"[NOTIFY STUB] route={route} transport={transport}: {message}")
    return 0


def create_ticket(user_id: str, platform: Platform, text: str) -> int:
    """Создаёт тикет оператору через in-memory мок."""
    return mock_create_ticket(user_id, platform, text)
