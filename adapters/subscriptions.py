"""Команды подписок, общие для Telegram и ВК."""

import logging
from dataclasses import dataclass
from typing import Literal

from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, Field

import db
from contract import Platform, TransportType
from db import add_subscription, list_subscriptions, normalize_transport, remove_subscription
from subscription_days import describe


def subscription_reply(command: str, user_id: str, platform: Platform) -> str:
    action, *args = command.split()
    action = action.partition("@")[0].lower()
    if action == "/my_subscriptions":
        subscriptions = list_subscriptions(user_id, platform)
        return "\n".join(
            describe(item.route, item.transport, item.days_mask, item.dates)
            for item in subscriptions
        ) or "Подписок пока нет."

    subscribe = action == "/subscribe"
    usage = "Формат: /subscribe 5 или /subscribe 5 tram" if subscribe else "Формат: /unsubscribe 5"
    if not args or len(args) > (2 if subscribe else 1):
        return usage
    try:
        route = int(args[0])
    except ValueError:
        return usage
    if not 0 < route < 2**63:
        return usage

    if not subscribe:
        return "Подписка удалена." if remove_subscription(user_id, platform, route) else "Подписка не найдена."

    transport = normalize_transport(args[1]) if len(args) == 2 else "bus"
    try:
        added = add_subscription(user_id, platform, route, transport)
    except ValueError:
        return "Выбери тип транспорта: bus, tram или trolleybus."
    return "Добавлено ✅" if added else "Уже подписаны."
