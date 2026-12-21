import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from vkbottle.exception_factory import VKAPIError

import db
from adapters import vk_adapter
from adapters.subscriptions import JourneyDraft, SubscriptionDraft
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


def test_vk_saves_journey_and_opens_it_from_menu(monkeypatch):
    chat = VKChat(monkeypatch)
    db.replace_schedule(74, "bus", [
        {"stop": "Дворец", "time": "14:00"}, {"stop": "Улица Четаева", "time": "14:19"},
    ], start_time="14:00")

    async def scenario():
        home = await chat.message("/menu")
        empty = await chat.click(2, 0, home)
        assert "Сохранённых поездок пока нет" in empty.args[0]
        saved = await chat.message("/trip bus 74 | Дворец | Улица Четаева | 13:55")
        assert "Поездка сохранена" in saved.args[0]
        listing = await chat.click(2, 0, home)
        assert "Дворец → Улица Четаева" in listing.args[0]

    asyncio.run(scenario())


def test_vk_setup_saves_subscription_only_after_confirmation(monkeypatch):
    chat = VKChat(monkeypatch)
    db.replace_schedule(74, "bus", [
        {"stop": "Дворец", "time": "14:00"}, {"stop": "Улица Четаева", "time": "14:19"},
    ], start_time="14:00")
    draft = SubscriptionDraft(74, "bus", 31, "14:00", "14:19",
                              (JourneyDraft("Дворец", "Улица Четаева", "14:00", 31),))
    monkeypatch.setattr(
        vk_adapter, "prepare_personal_setup",
        lambda text: ([draft], "Сохранить? Ответь «да» или «нет»."),
    )

    async def scenario():
        question = await chat.message("/setup")
        assert "Опиши регулярные поездки" in question.args[0]
        confirmation = await chat.message("По будням езжу на автобусе 74")
        assert "Сохранить?" in confirmation.args[0]
        assert db.list_subscriptions("17", "vk") == []
        saved = await chat.message("да")
        assert "Настройки поездок сохранены" in saved.args[0]
        listing = await chat.message("/trips")
        assert "Дворец → Улица Четаева" in listing.args[0]

    asyncio.run(scenario())
    subscription, = db.list_subscriptions("17", "vk")
    assert (subscription.route, subscription.transport, subscription.days_mask) == (74, "bus", 31)


def test_vk_menu_route_and_manual_input(monkeypatch):
    chat = VKChat(monkeypatch)
    db.replace_schedule(5, "tram", [
        {"stop": "Вокзал" if index == 0 else f"Остановка {index + 1}", "time": f"06:0{index}"}
        for index in range(7)
    ])

    async def scenario():
        start = await chat.message("/start")
        assert "Транспортный бот" in start.args[0]
        transport = await chat.click(0, 1, start)
        route = await chat.click(1, 0, transport)
        bad = await chat.message("пять")
        assert "например 5" in bad.args[0]
        timetable = await chat.click(0, 0, route)
        assert "● 06:00 · Вокзал" in timetable.args[0]
        assert "Остановки по расписанию · 1/2" in timetable.args[0]
        assert "├ 06:01 · Остановка 2" in timetable.args[0]
        rows = json.loads(timetable.kwargs["keyboard"])["buttons"]
        assert [[button["action"]["label"] for button in row] for row in rows] == [
            ["Дальше ›"], ["‹ Выбрать маршрут", "⌂ Главное меню"],
        ]
        next_page = await chat.click(0, 0, timetable)
        assert "Остановки по расписанию · 2/2" in next_page.args[0]
        assert "■ 06:06 · Остановка 7" in next_page.args[0]
        assert "Вокзал" not in next_page.args[0]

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
        subscriptions = (await chat.message("/my_subscriptions")).args[0]
        assert "Трамвай №5" in subscriptions and "каждый день" in subscriptions
        assert db.list_subscriptions("17", "vk")[0].days_mask == 127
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


def test_vk_status_command_and_draft_cancellation(monkeypatch):
    chat = VKChat(monkeypatch)
    identifier = db.create_proposal("17", "vk", "Сообщение о поломке")
    db.save_report_draft("17", "vk", {"raw_text": "Вижу ДТП"})

    async def scenario():
        await chat.message("/setup")
        reply = await chat.message(f"/status {identifier}")
        assert "на проверке" in reply.args[0]
        assert db.get_report_draft("17", "vk")
        reply = await chat.message("/cancel_report")
        assert "отменён" in reply.args[0]
        assert db.get_report_draft("17", "vk") is None

    asyncio.run(scenario())


def test_vk_new_routes_and_separate_trip_pages(monkeypatch):
    chat = VKChat(monkeypatch)
    path = Path(__file__).resolve().parents[1] / "data" / "schedules.json"
    db.import_schedules(json.loads(path.read_text(encoding="utf-8")))

    async def click_label(screen, label):
        rows = json.loads(screen.kwargs["keyboard"])["buttons"]
        row, column = next((r, c) for r, buttons in enumerate(rows) for c, item in enumerate(buttons)
                           if item["action"]["label"] == label)
        return await chat.click(row, column, screen)

    async def scenario():
        routes = await click_label(await chat.message("/schedule"), "🚌 Автобус")
        assert "1/3" in routes.args[0]
        routes = await click_label(routes, "Дальше ›")
        departures = await click_label(routes, "№74")
        assert "Выбери отправление" in departures.args[0]
        trip = await click_label(departures, "20:00")
        assert "Рейс в 20:00" in trip.args[0] and "20:05 · Татнефть Арена" in trip.args[0]
        assert "14:05" not in trip.args[0]
        end = await click_label(trip, "Дальше ›")
        assert "20:36 · Улица Г.Тукая" in end.args[0]
        assert "Выбери отправление" in (await click_label(end, "‹ Другой рейс")).args[0]

    asyncio.run(scenario())


def test_vk_free_text_schedule_by_stop_and_time(monkeypatch):
    chat = VKChat(monkeypatch)
    asked = []
    monkeypatch.setattr(
        vk_adapter,
        "ask",
        lambda user_id, platform, text: asked.append((user_id, platform, text))
        or AgentResponse("Ответ агента"),
    )

    reply = asyncio.run(chat.message("Какой автобус приедет в 6:40 на остановку «Больница»?"))
    assert reply.args[0].startswith("Ответ агента")
    assert asked == [("17", "vk", "Какой автобус приедет в 6:40 на остановку «Больница»?")]
