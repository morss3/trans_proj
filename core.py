"""Реализации контрактных функций транспортного бота."""

import asyncio
from typing import Any

import db
import incidents
from contract import AgentResponse, Incident, ParsedEvent, Platform, TransportType
from event_parser import process_event as _impl
from graph import graph
from journeys import reply_to_command as reply_to_journey_command
from passenger_reports import reply_to_report_command
from rag import rag_search as search_knowledge_base


def ask(user_id: str, platform: Platform, text: str) -> AgentResponse:
    """Передаёт вопрос агенту и при необходимости создаёт тикет оператору."""
    reply = reply_to_journey_command(user_id, platform, text)
    if reply is None:
        reply = reply_to_report_command(user_id, platform, text)
    if reply is not None:
        return AgentResponse(text=reply)
    result = graph.invoke(
        {
            "messages": [("user", text)],
            "user_id": user_id,
            "platform": platform,
            "intent": "faq",
            "route": None,
            "transport": None,
            "destination": None,
            "tool_result": None,
            "response": None,
            "escalated": False,
            "ticket_id": None,
            "confidence": 0.0,
            "user_dissatisfied": False,
            "wants_operator": False,
            "trips": [],
            "incident_found": False,
            "subscription_action": None,
            "journey_action": None,
            "journey_filter": None,
            "origin_stop": None,
            "destination_stop": None,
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
    incident, created = db.save_incident(event, dispatcher_id)
    if created:
        notify_subscribers(
            incident.route,
            incident.transport,
            f"Задержка на маршруте {incident.route}: {incident.reason}",
            incident=incident,
        )
    return incident


def resolve_incident(incident_id: int, dispatcher_id: str) -> Incident:
    """Закрывает инцидент и инициирует уведомление о восстановлении движения."""
    return incidents.resolve(incident_id, dispatcher_id)[0]


def get_active_incidents(
    route: int, transport: TransportType
) -> list[Incident]:
    """Возвращает активные инциденты для маршрута из SQLite."""
    return db.get_active_incidents(route, transport)


def rag_search(
    query: str, top_k: int = 5, filters: dict | None = None
) -> list[dict[str, Any]]:
    """Ищет FAQ и общие сведения в Qdrant с оценкой релевантности."""
    return search_knowledge_base(query, top_k, filters)


def get_schedule(route: int, transport: TransportType) -> list[dict]:
    """Возвращает расписание маршрута из SQLite."""
    return db.get_schedule(route, transport)


def notify_subscribers(
    route: int, transport: TransportType, message: str, *, incident: Incident | None = None,
) -> int:
    """Отправляет уведомления подписчикам маршрута."""
    from notifier import notify_subscribers as send_notifications

    return asyncio.run(send_notifications(route, transport, message, incident=incident))


def create_ticket(user_id: str, platform: Platform, text: str) -> int:
    """Сохраняет тикет оператора в SQLite."""
    return db.create_ticket(user_id, platform, text)
