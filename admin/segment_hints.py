"""Подсказки по участку из текста сообщения и направленных рейсов."""

import re
from functools import lru_cache

from journeys import stop_key

CLOSURE = re.compile(r"\b(?:перекры\w*|закрыт\w*|заблокирован\w*|запрещ[её]н\w*|"
                     r"не\s+мож\w*\s+проехать)\b")
OPEN = re.compile(r"\b(?:не\s+(?:перекрыт|закрыт|заблокирован)\w*|нет\s+перекрытия|перекрытие\s+снято)\b")


@lru_cache(maxsize=512)
def stop_pattern(name):
    words = re.findall(r"\w+", stop_key(name))
    patterns = []
    for word in words:
        if word.endswith("ец") and len(word) >= 5:
            patterns.append(re.escape(word[:-2]) + r"(?:ец|ца|цу|це|цом)")
        elif word.endswith("а") and len(word) >= 4:
            patterns.append(re.escape(word[:-1]) + r"(?:а|ы|у|е|ой)")
        elif word.endswith("я") and len(word) >= 4:
            patterns.append(re.escape(word[:-1]) + r"(?:я|и|ю|е|ей)")
        else:
            patterns.append(re.escape(word))
    return r"(?<!\w)" + r"[\W_]*".join(patterns) + r"(?!\w)" if patterns else r"(?!)"


def hints(raw_text, routes, segments):
    """Заполняет поля только при единственном явно указанном направлении."""
    text = stop_key(raw_text)
    if not text:
        return None, []
    mentions_closure = bool(CLOSURE.search(text)) and not OPEN.search(text)
    allowed = set(routes)
    nearby = {}
    explicit = {}
    for (transport, route), edges in segments.items():
        if allowed and (transport, route) not in allowed:
            continue
        for origin, destination in edges:
            pair = (origin, destination)
            key = tuple(map(stop_key, pair))
            if key in nearby:
                continue
            start, end = map(stop_pattern, pair)
            if not (re.search(start, text) or re.search(end, text)):
                continue
            nearby[key] = pair
            if not mentions_closure:
                continue
            if re.search(rf"\bот\s+(?:остановки\s+)?{start}\s+до\s+(?:остановки\s+)?{end}", text):
                explicit[key] = pair
            elif re.search(rf"{start}\s*(?:→|->)\s*{end}", text):
                explicit[key] = pair
    if len(explicit) == 1:
        return next(iter(explicit.values())), []
    return None, list((explicit or nearby).values())
