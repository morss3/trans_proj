"""Панель и адаптеры используют один реестр db.py."""
import logging
from datetime import datetime
from zoneinfo import ZoneInfo

import db
from contract import Incident
from subscription_days import get_subscribers_today


def now():
    return datetime.now(ZoneInfo("Europe/Moscow")).replace(tzinfo=None, microsecond=0)


def get(incident_id):
    with db.get_conn() as conn:
        row = conn.execute("SELECT * FROM incidents WHERE id=?", (incident_id,)).fetchone()
        return db._row_to_incident(row) if row else None


def search(route=None, transport=None, status="active"):
    filters = {"route": route, "transport": db.normalize_transport(transport) if transport else None,
               "status": status}
    params = {k: v for k, v in filters.items() if v is not None}
    where = " AND ".join(f"{key}=:{key}" for key in params) or "1"
    with db.get_conn() as conn:
        rows = conn.execute(f"SELECT * FROM incidents WHERE {where} ORDER BY start_time DESC,id DESC", params)
        return [db._row_to_incident(row) for row in rows]


def values(event):
    end = event.expected_end_time
    return (event.route, event.transport, event.reason, event.start_time.isoformat(),
            end.isoformat() if end else None)


LABELS = {"tram": "Трамвай", "bus": "Автобус", "trolleybus": "Троллейбус"}


def passenger_message(item):
    text = f"{LABELS[item.transport]} №{item.route}. {item.notification or item.reason}"
    if item.expected_end_time:
        text += f" Ожидаемое окончание: {item.expected_end_time:%d.%m %H:%M} МСК."
    return text


def confirm_group(events, token):
    saved = db.save_group(events, token)
    return [deliver(item, created) for item, created in saved]


def deliver(item, created):
    if not created:
        return item, "existing"
    return item, "created" if _notify(item, passenger_message(item)) else "partial"


def _notify(item: Incident, message: str) -> bool:
    """Доставляет сообщение подходящим подписчикам, сохраняя инцидент при сбое."""
    try:
        recipients = get_subscribers_today(item.route, item.transport, incident=item)
        if not recipients:
            return True
        from core import notify_subscribers

        sent = notify_subscribers(item.route, item.transport, message, incident=item)
        return sent >= len(recipients)
    except Exception as exc:
        logging.warning("Ошибка рассылки после записи №%s (%s)", item.id, type(exc).__name__)
        return False


def update(incident_id, event):
    with db.get_conn() as conn:
        return conn.execute("""UPDATE incidents SET route=?,transport=?,reason=?,
            start_time=?,expected_end_time=?,severity=?,street=? WHERE id=? AND status='active'""",
            (*values(event), event.severity, event.street, incident_id)).rowcount == 1


def resolve(incident_id: int, dispatcher_id: str) -> tuple[Incident, bool]:
    """После закрытия последней задержки уведомляет о восстановлении движения."""
    item, route_clear = db.resolve_with_route_status(incident_id, dispatcher_id)
    if not route_clear:
        return item, True
    labels = {"bus": "автобуса", "tram": "трамвая", "trolleybus": "троллейбуса"}
    message = f"Движение {labels[item.transport]} №{item.route} восстановлено."
    return item, _notify(item, message)
