import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from vkbottle.exception_factory import VKAPIError

import db
from adapters import vk_adapter
from adapters.messenger import DeliveryRateLimited
from contract import AgentResponse


class VKChat:
    def __init__(self, monkeypatch):
        monkeypatch.setenv("VK_TOKEN", "offline")
        self.adapter = vk_adapter.VKAdapter()
        self.handler = self.adapter.bot.labeler.message_view.handlers[-1]

    async def message(self, text: str, user_id: int = 17, payload: dict | None = None):
        answer = AsyncMock()
        message = SimpleNamespace(
            text=text, from_id=user_id, peer_id=42, answer=answer,
            get_payload_json=lambda: payload,
        )
        await self.handler.handle(message)
        return answer.call_args

    async def click(self, row, column, answer, user_id: int = 17):
        data = json.loads(answer.kwargs["keyboard"])
        button = data["buttons"][row][column]["action"]
        payload = button["payload"]
        if isinstance(payload, str):
            payload = json.loads(payload)
        return await self.message(button["label"], user_id, payload)


def test_vk_menu_route_and_manual_input(monkeypatch):
    chat = VKChat(monkeypatch)
    db.replace_schedule(5, "tram", [{"stop": "Вокзал", "time": "06:00"}])

    async def scenario():
        start = await chat.message("/start")
        assert "Транспортный бот" in start.args[0]
        transport = await chat.click(0, 1, start)
        route = await chat.click(1, 0, transport)
        bad = await chat.message("пять")
        assert "например 5" in bad.args[0]
        timetable = await chat.click(0, 0, route)
        assert "06:00 · Вокзал" in timetable.args[0]

        await chat.click(1, 0, transport)
        missing = await chat.message("99")
        assert "нет в базе" in missing.args[0]

    asyncio.run(scenario())


def test_vk_keeps_commands_and_checks_rating_owner(monkeypatch):
    chat = VKChat(monkeypatch)
    monkeypatch.setattr(
        vk_adapter, "ask",
        lambda user_id, platform, text: AgentResponse(f"{platform}/{user_id}: {text}"),
    )

    async def scenario():
        assert "Добавлено" in (await chat.message("/subscribe 5 tram")).args[0]
        assert "Трамвай №5" in (await chat.message("/my_subscriptions")).args[0]
        assert "удалена" in (await chat.message("/unsubscribe 5")).args[0]
        assert not db.list_subscriptions("17", "vk")

        reply = await chat.message("Что с трамваем?")
        assert reply.args[0].startswith("vk/17: Что с трамваем?")
        denied = await chat.click(0, 4, reply, user_id=18)
        assert "недоступна" in denied.args[0]
        rated = await chat.click(0, 4, reply)
        assert "5/5" in rated.args[0]
        assert db.get_dialogs()[0]["rating"] == 5

    asyncio.run(scenario())


def test_vk_adapter_normalizes_api_limits(monkeypatch):
    chat = VKChat(monkeypatch)
    assert chat.adapter.get_user_id(SimpleNamespace(from_id=17)) == "17"
    request = AsyncMock(side_effect=VKAPIError[6](error_msg="test rate limit"))
    monkeypatch.setattr(chat.adapter.bot.api, "request", request)

    with pytest.raises(DeliveryRateLimited) as caught:
        asyncio.run(chat.adapter.send_message("17", "Тест"))
    assert caught.value.retry_after == 1
