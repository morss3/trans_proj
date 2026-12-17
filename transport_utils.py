import re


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
    if key in TRANSPORT_MAP:
        return TRANSPORT_MAP[key]

    for pattern, normalized in (
        (r"\bтрамва\w*\b", "tram"),
        (r"\bавтобус\w*\b", "bus"),
        (r"\bтроллейбус\w*\b", "trolleybus"),
    ):
        if re.search(pattern, key):
            return normalized
    return key
