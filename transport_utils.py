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
