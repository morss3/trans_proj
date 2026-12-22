"""Панель и адаптеры используют один реестр db.py."""
import asyncio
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


def _route_message(item, transport, route):
    text = f"{LABELS[transport]} №{route}. {item.notification or item.reason}"
    if item.expected_end_time:
        text += f" Ожидаемое окончание: {item.expected_end_time:%d.%m %H:%M} МСК."
    return text


def passenger_message(item):
    return _route_message(item, item.transport, item.route)


def confirm_group(events, token):
    saved = db.save_group(events, token)
    return [deliver(item, created) for item, created in saved]


def deliver(item, created):
    if not created:
        return item, "existing"
    if item.block_from:
        journeys_notified = _notify_journeys(item)
        subscribers_notified = _notify_segment_subscribers(item)
        return item, "created" if journeys_notified and subscribers_notified else "partial"
    return item, "created" if _notify(item, passenger_message(item)) else "partial"


def _segment_subscriber_messages(item, recovery=False):
    """Собирает по одному сообщению на получателя для маршрутов того же вида транспорта через участок."""
    from journeys import segment_routes

    grouped = {}
    for transport, route in segment_routes(item):
        subscribers = get_subscribers_today(route, transport, incident=item)
        if not subscribers:
            continue
        if recovery:
            label = {"bus": "автобуса", "tram": "трамвая", "trolleybus": "троллейбуса"}[transport]
            text = f"Движение {label} №{route} восстановлено."
        else:
            text = _route_message(item, transport, route)
        for subscriber in subscribers:
            lines = grouped.setdefault((subscriber.platform, subscriber.user_id), [])
            if text not in lines:
                lines.append(text)
    return {key: "\n".join(lines) for key, lines in grouped.items()}


def _notify_segment_subscribers(item, *, recovery=False):
    """Доставляет сообщение подписчикам маршрутов того же вида транспорта через участок."""
    from notifier import send_passenger_messages

    try:
        messages = _segment_subscriber_messages(item, recovery=recovery)
        if not messages:
            return True
        sent = asyncio.run(send_passenger_messages(messages))
        return len(sent) == len(messages)
    except Exception as exc:
        logging.warning("Ошибка рассылки подписчикам участка по инциденту №%s (%s)",
                        item.id, type(exc).__name__)
        return False


def _notify_journeys(item, *, recovery=False):
    from journeys import claim_recovery_notifications, mark_notified, notifications
    from notifier import send_passenger_messages

    try:
        if recovery:
            messages = claim_recovery_notifications(item)
        else:
            if get(item.id).status == "resolved":
                return True
            messages = notifications(item)
        if not messages:
            return True
        sent = asyncio.run(send_passenger_messages(messages))
        if not recovery and mark_notified(item.id, sent) == "resolved":
            return _notify_journeys(item, recovery=True) and len(sent) == len(messages)
        return len(sent) == len(messages)
    except Exception as exc:
        logging.warning("Ошибка доставки для поездок по инциденту №%s (%s)", item.id, type(exc).__name__)
        return False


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
    item = get(incident_id)
    if not item:
        return False
    if item.block_from or event.block_from or event.block_to:
        previous = (item.transport, item.route, item.block_from, item.block_to, item.start_time, item.expected_end_time)
        changed = (event.transport, event.route, event.block_from, event.block_to, event.start_time, event.expected_end_time)
        if previous != changed:
            from journeys import SegmentError

            raise SegmentError("Для другого участка или периода закройте текущий инцидент и создайте новый.")
    with db.get_conn() as conn:
        return conn.execute("""UPDATE incidents SET route=?,transport=?,reason=?,
            start_time=?,expected_end_time=?,severity=?,street=?,
            notification=COALESCE(NULLIF(?, ''), notification) WHERE id=? AND status='active'""",
            (*values(event), event.severity, event.street, event.notification, incident_id)).rowcount == 1


def resolve(incident_id: int, dispatcher_id: str) -> tuple[Incident, bool]:
    """После закрытия последней задержки уведомляет о восстановлении движения."""
    item, route_clear = db.resolve_with_route_status(incident_id, dispatcher_id)
    if item.block_from:
        journeys_notified = _notify_journeys(item, recovery=True)
        subscribers_notified = _notify_segment_subscribers(item, recovery=True)
        return item, journeys_notified and subscribers_notified
    if not route_clear:
        return item, True
    labels = {"bus": "автобуса", "tram": "трамвая", "trolleybus": "троллейбуса"}
    message = f"Движение {labels[item.transport]} №{item.route} восстановлено."
    return item, _notify(item, message)
