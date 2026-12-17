from datetime import datetime, timedelta

from contract import Incident, ParsedEvent, Platform, Subscription, TransportType
from transport_utils import normalize_transport


_incidents_store: list[Incident] = [
    Incident(
        id=1,
        route=5,
        transport="tram",
        reason="ДТП на проспекте Ленина",
        status="active",
        start_time=datetime.now(),
        expected_end_time=datetime.now() + timedelta(minutes=20),
        dispatcher_id="mock",
    )
]
_next_id = 1
_tickets_store: list[dict] = []
_next_ticket_id = 1
_subscriptions: list[Subscription] = []


def mock_get_active_incidents(route: int, transport: str) -> list[Incident]:
    """Мок: возвращает фейковый инцидент для теста."""
    transport_norm = normalize_transport(transport)
    if route == 5 and transport_norm == "tram":
        inc = Incident(
            id=1, route=5, transport="tram",
            reason="ДТП на проспекте Ленина",
            status="active",
            start_time=datetime.now(),
            expected_end_time=datetime.now() + timedelta(minutes=20),
            dispatcher_id="mock"
        )
        return [inc]
    return []


def mock_get_all_active_incidents() -> list[Incident]:
    """Мок: возвращает ВСЕ активные инциденты в городе (без фильтра)."""
    return [i for i in _incidents_store if i.status == "active"]


def mock_confirm_incident(event: ParsedEvent, dispatcher_id: str) -> Incident:
    """Мок: сохраняет инцидент в память и возвращает его с id."""
    global _next_id
    incident = Incident(
        id=_next_id,
        route=event.route,
        transport=event.transport,
        reason=event.reason,
        status="active",
        start_time=datetime.now(),
        expected_end_time=datetime.now() + timedelta(minutes=20),
        dispatcher_id=dispatcher_id,
    )
    _incidents_store.append(incident)
    _next_id += 1
    return incident


def mock_resolve_incident(incident_id: int, dispatcher_id: str) -> Incident | None:
    """Мок: закрывает инцидент по id."""
    for i in _incidents_store:
        if i.id == incident_id:
            i.status = "resolved"
            return i
    return None


def mock_create_ticket(user_id: str, platform: Platform, text: str) -> int:
    """Создаёт тикет оператора в памяти и возвращает его идентификатор."""
    global _next_ticket_id
    ticket_id = _next_ticket_id
    _tickets_store.append({
        "id": ticket_id,
        "user_id": user_id,
        "platform": platform,
        "text": text,
    })
    _next_ticket_id += 1
    return ticket_id


def clear_mocks() -> None:
    """Очищает хранилище (для тестов)."""
    global _incidents_store, _next_id, _tickets_store, _next_ticket_id
    _incidents_store = []
    _next_id = 1
    _tickets_store = []
    _next_ticket_id = 1
    _subscriptions.clear()


def add_subscription(user_id: str, platform: Platform, route: int, transport: TransportType) -> bool:
    for s in _subscriptions:
        if s.user_id == user_id and s.platform == platform and s.route == route:
            return False
    _subscriptions.append(Subscription(user_id, platform, route, transport))
    return True


def remove_subscription(user_id: str, platform: Platform, route: int) -> bool:
    global _subscriptions
    before = len(_subscriptions)
    _subscriptions = [s for s in _subscriptions if not (s.user_id == user_id and s.platform == platform and s.route == route)]
    return len(_subscriptions) < before


def list_subscriptions(user_id: str, platform: Platform) -> list[Subscription]:
    return [s for s in _subscriptions if s.user_id == user_id and s.platform == platform]
