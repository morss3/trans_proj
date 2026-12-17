import json
import os

TRANSPORT_MAP = {
    "трамвай": "tram",
    "трамваи": "tram",
    "автобус": "bus",
    "автобусы": "bus",
    "троллейбус": "trolleybus",
    "троллейбусы": "trolleybus",
}


def normalize_transport(transport: str) -> str:
    """Приводит русское или английское название транспорта к каноническому."""
    if not transport:
        return "bus"
    key = transport.strip().lower()
    return TRANSPORT_MAP.get(key, key)


class DirectoryError(RuntimeError):
    pass


def known_route(transport, route):
    raw = os.getenv("DISPATCHER_ROUTES")
    if not raw:
        return True
    try:
        directory = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise DirectoryError from exc
    if not isinstance(directory, dict) or not all(
        key in ("bus", "tram", "trolleybus") and isinstance(numbers, list)
        and all(type(n) is int and n > 0 for n in numbers)
        for key, numbers in directory.items()
    ):
        raise DirectoryError
    return route in directory.get(transport, [])
