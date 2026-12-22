"""Подсказки по участку из текста сообщения и направленных рейсов."""

import re
from functools import lru_cache

from journeys import stop_key

CLOSURE = re.compile(r"\b(?:перекры\w*|закрыт\w*|заблокирован\w*|запрещ[её]н\w*|"
                     r"не\s+мож\w*\s+проехать|не\s+(?:ход\w*|езд\w*|курсир\w*|работа\w*)|"
                     r"движени\w*\s+(?:остановлен\w*|прекращ\w*|нет))\b")
OPEN = re.compile(r"\b(?:не\s+(?:перекрыт|закрыт|заблокирован)\w*|нет\s+перекрытия|перекрытие\s+снято)\b")


_GENERIC_STOP_WORDS = {
    "улица", "улицы", "улице", "улицу", "улицей", "ул", "остановка", "остановки",
    "остановке", "остановку", "проспект", "пр", "переулок", "бульвар", "шоссе",
    "ск", "г", "им",
}


@lru_cache(maxsize=512)
def stop_pattern(name):
    words = re.findall(r"\w+", stop_key(name))
    patterns = []
    for word in words:
        if word.endswith("ец") and len(word) >= 5:
            pattern = re.escape(word[:-2]) + r"(?:ец|ца|цу|це|цом)"
        elif word.endswith("а") and len(word) >= 4:
            pattern = re.escape(word[:-1]) + r"(?:а|ы|у|е|ой)"
        elif word.endswith("я") and len(word) >= 4:
            pattern = re.escape(word[:-1]) + r"(?:я|и|ю|е|ей)"
        else:
            pattern = re.escape(word)
        if word in _GENERIC_STOP_WORDS or len(word) == 1:
            pattern = f"(?:{pattern})?"
        patterns.append(pattern)
    return r"(?<!\w)" + r"[\W_]*".join(patterns) + r"(?!\w)" if patterns else r"(?!)"


def _matches(pair, text, mentions_closure, explicit_only):
    """Возвращает вид совпадения: "explicit", "nearby" или None."""
    origin, destination = pair
    start, end = map(stop_pattern, pair)
    if not (re.search(start, text) or re.search(end, text)):
        return None
    if not explicit_only:
        return "nearby"
    if not mentions_closure:
        return None
    if re.search(rf"\bот\s+(?:остановки\s+)?{start}\s+до\s+(?:остановки\s+)?{end}", text):
        return "explicit"
    if re.search(rf"{start}\s*(?:→|->)\s*{end}", text):
        return "explicit"
    return None


def _collect(text, routes, items, mentions_closure, explicit_only):
    allowed = set(routes)
    found = {}
    for (transport, route), pairs in items.items():
        if allowed and (transport, route) not in allowed:
            continue
        for pair in pairs:
            key = tuple(map(stop_key, pair))
            if key in found:
                continue
            if _matches(pair, text, mentions_closure, explicit_only):
                found[key] = pair
    return found


def neighbors(stop, routes, segments):
    """Соседние участки расписания, проходящие через названную остановку."""
    key = stop_key(stop or "")
    if not key:
        return []
    allowed = set(routes)
    found = []
    seen = set()
    for (transport, route), pairs in segments.items():
        if allowed and (transport, route) not in allowed:
            continue
        for pair in pairs:
            if key not in map(stop_key, pair):
                continue
            pair_key = tuple(map(stop_key, pair))
            if pair_key not in seen:
                seen.add(pair_key)
                found.append(pair)
    return found


def hints(raw_text, routes, segments, paths=None):
    """Заполняет поля только при единственном явно указанном направлении.

    paths — все направленные пары остановок рейса, включая участки с промежуточными
    остановками. segments — только соседние пары, из них берутся кнопки-подсказки.
    """
    text = stop_key(raw_text)
    if not text:
        return None, []
    mentions_closure = bool(CLOSURE.search(text)) and not OPEN.search(text)
    explicit = _collect(text, routes, paths if paths is not None else segments,
                        mentions_closure, explicit_only=True)
    if len(explicit) == 1:
        return next(iter(explicit.values())), []
    if explicit:
        return None, list(explicit.values())
    nearby = _collect(text, routes, segments, mentions_closure, explicit_only=False)
    return None, list(nearby.values())
