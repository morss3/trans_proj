import asyncio
import json
from datetime import datetime, timezone
from itertools import count
from pathlib import Path
from unittest.mock import AsyncMock

from aiogram.methods import AnswerCallbackQuery, EditMessageText, SendMessage
from aiogram.types import CallbackQuery, Chat, Message, Update, User

import db
from adapters import telegram_adapter, telegram_menu as menu
from adapters.subscriptions import JourneyDraft, SubscriptionDraft
from contract import AgentResponse, ParsedEvent


class TelegramChat:
    """Прогоняет обновления через настоящий Dispatcher с подставным HTTP-клиентом."""

    def __init__(self, monkeypatch):
        monkeypatch.setenv("TELEGRAM_BOT_KEY", "123456:offline")
        self.adapter = telegram_adapter.TelegramAdapter()
        self.session = AsyncMock(return_value=True)
        self.adapter.bot.session = self.session
        self.ids = count(1)

    async def message(self, text: str, user_id: int = 17):
        number = next(self.ids)
        update = Update(update_id=number, message=self._message(number, text, user_id))
        return await self._process(update)

    async def click(self, data: str, user_id: int = 17):
        number = next(self.ids)
        callback = CallbackQuery(
            id=str(number), chat_instance="test", from_user=self._user(user_id),
            message=self._message(number, "Меню", user_id), data=data,
        )
        return await self._process(Update(update_id=number, callback_query=callback))

    async def _process(self, update):
        self.session.reset_mock()
        await self.adapter.dp.feed_update(self.adapter.bot, update)
        return [call.args[1] for call in self.session.await_args_list]

    @staticmethod
    def _user(user_id):
        return User(id=user_id, is_bot=False, first_name="Пассажир")

    def _message(self, number, text, user_id):
        return Message(
            message_id=number, text=text, date=datetime.now(timezone.utc),
            from_user=self._user(user_id), chat=Chat(id=17, type="private"),
        )


def test_schedule_from_buttons_and_manual_route(monkeypatch):
    chat = TelegramChat(monkeypatch)
    db.replace_schedule(5, "tram", [
        {"stop": "Вокзал <центр>", "time": "06:00"},
        {"stop": "Площадь", "time": "06:06"},
    ])

    async def scenario():
        start, = await chat.message("/start")
        assert isinstance(start, SendMessage)
        keys = start.reply_markup.inline_keyboard
        assert [button.text for row in keys for button in row] == [
            "🚦 Задержки", "🕒 Расписание", "🔔 Мои подписки", "💬 Задать вопрос", "🧭 Мои поездки",
        ]
        ack, transport = await chat.click(keys[0][1].callback_data)
        assert isinstance(ack, AnswerCallbackQuery) and isinstance(transport, EditMessageText)
        _, routes = await chat.click(transport.reply_markup.inline_keyboard[1][0].callback_data)
        quick_route = routes.reply_markup.inline_keyboard[0][0]
        assert quick_route.text == "№5"
        invalid, = await chat.message("не номер")
        assert "например 5" in invalid.text
        _, schedule = await chat.click(quick_route.callback_data)
        assert "Схема маршрута" in schedule.text
        assert "● 06:00 · Вокзал &lt;центр&gt;" in schedule.text
        assert "■ 06:06 · Площадь" in schedule.text
        buttons, = schedule.reply_markup.inline_keyboard
        assert [button.text for button in buttons] == ["‹ Выбрать маршрут", "⌂ Главное меню"]

        _, legacy_schedule = await chat.click("sd:tram:5:0:1")
        assert legacy_schedule.text == schedule.text

        _, _ = await chat.click(menu.Route(action="schedule", transport="bus").pack())
        missing, = await chat.message("99")
        assert "Автобус №99" in missing.text and "нет в базе" in missing.text

    asyncio.run(scenario())


def test_telegram_saves_journey_and_opens_it_from_menu(monkeypatch):
    chat = TelegramChat(monkeypatch)
    db.replace_schedule(74, "bus", [
        {"stop": "Дворец", "time": "14:00"}, {"stop": "Улица Четаева", "time": "14:19"},
    ], start_time="14:00")

    async def scenario():
        saved, = await chat.message("/trip автобус 74 | Дворец | Улица Четаева | 13:55")
        assert "Поездка сохранена" in saved.text
        _, listing = await chat.click(menu.Menu(action="trips").pack())
        assert "Дворец → Улица Четаева" in listing.text
        deleted, = await chat.message("/trip_remove 1")
        assert "Поездка удалена" in deleted.text

    asyncio.run(scenario())


def test_telegram_setup_saves_subscription_only_after_confirmation(monkeypatch):
    chat = TelegramChat(monkeypatch)
    db.replace_schedule(74, "bus", [
        {"stop": "Дворец", "time": "14:00"}, {"stop": "Улица Четаева", "time": "14:19"},
    ], start_time="14:00")
    draft = SubscriptionDraft(74, "bus", 31, "14:00", "14:19",
                              (JourneyDraft("Дворец", "Улица Четаева", "14:00", 31),))
    monkeypatch.setattr(
        telegram_adapter, "prepare_personal_setup",
        lambda text: ([draft], "Сохранить? Ответь «да» или «нет»."),
    )

    async def scenario():
        question, = await chat.message("/setup")
        assert "Опиши регулярные поездки" in question.text
        confirmation, = await chat.message("По будням езжу на автобусе 74")
        assert "Сохранить?" in confirmation.text
        assert db.list_subscriptions("17", "telegram") == []
        saved, = await chat.message("да")
        assert "Настройки поездок сохранены" in saved.text
        listing, = await chat.message("/trips")
        assert "Дворец → Улица Четаева" in listing.text

    asyncio.run(scenario())
    subscription, = db.list_subscriptions("17", "telegram")
    assert (subscription.route, subscription.transport, subscription.days_mask) == (74, "bus", 31)


def test_menu_uses_active_incidents_and_keeps_free_text(monkeypatch):
    chat = TelegramChat(monkeypatch)
    db.confirm_incident(ParsedEvent(5, "tram", "Ремонт & работы", 1.0, ""), "test")
    monkeypatch.setattr(
        telegram_adapter, "ask",
        lambda user_id, platform, text: AgentResponse(f"{platform}/{user_id}: {text}"),
    )

    async def scenario():
        overview, = await chat.message("/delays")
        assert "Трамвай №5" in overview.text and "Ремонт &amp; работы" in overview.text
        await chat.click(menu.Route(action="route_delay", transport="bus").pack())
        route, = await chat.message("5")
        assert "нет активных задержек" in route.text
        await chat.click(menu.Route(action="schedule", transport="tram").pack())
        await chat.message("/menu")
        reply, = await chat.message("Как подписаться?")
        assert reply.text.startswith("telegram/17: Как подписаться?")
        selected = reply.reply_markup.inline_keyboard[0][3]
        unrelated, = await chat.click(selected.callback_data, user_id=18)
        assert "недоступна" in unrelated.text
        rated, = await chat.click(selected.callback_data)
        assert "4/5" in rated.text
        assert db.get_dialogs()[0]["rating"] == 4

    asyncio.run(scenario())


def test_exact_unsubscribe_and_legacy_command(monkeypatch):
    chat = TelegramChat(monkeypatch)

    async def scenario():
        reply, = await chat.message("/subscribe 5")
        assert "Добавлено" in reply.text
        _, reply = await chat.click(menu.Route(action="subscribe", transport="tram", route=5).pack())
        assert "Подписка добавлена" in reply.text
        subscriptions, = await chat.message("/my_subscriptions")
        remove_tram = next(
            row[0] for row in subscriptions.reply_markup.inline_keyboard if "Трамвай №5" in row[0].text
        )
        assert "каждый день" in remove_tram.text
        db.add_subscription("18", "telegram", 5, "tram")
        rejected, = await chat.click(remove_tram.callback_data, user_id=18)
        assert rejected.show_alert
        assert db.list_subscriptions("18", "telegram")
        _, reply = await chat.click(remove_tram.callback_data)
        assert "Подписка удалена" in reply.text
        assert [(sub.route, sub.transport) for sub in db.list_subscriptions("17", "telegram")] == [(5, "bus")]
        assert db.list_subscriptions("17", "telegram")[0].days_mask == 127
        await chat.message("/unsubscribe 5")
        assert not db.list_subscriptions("17", "telegram")

    asyncio.run(scenario())


def test_report_status_command_available_while_choosing_route(monkeypatch):
    chat = TelegramChat(monkeypatch)
    identifier = db.create_proposal("17", "telegram", "Сообщение о ДТП")

    async def scenario():
        await chat.click(menu.Route(action="schedule", transport="bus").pack())
        reply, = await chat.message(f"/status {identifier}")
        assert "на проверке" in reply.text
        hidden, = await chat.message(f"/status {identifier}", user_id=18)
        assert "не найдено" in hidden.text

    asyncio.run(scenario())


def test_new_schedule_route_pages_and_trip_navigation(monkeypatch):
    chat = TelegramChat(monkeypatch)
    path = Path(__file__).resolve().parents[1] / "data" / "schedules.json"
    db.import_schedules(json.loads(path.read_text(encoding="utf-8")))

    async def click_label(screen, text):
        button = next(b for row in screen.reply_markup.inline_keyboard for b in row if b.text == text)
        _, updated = await chat.click(button.callback_data)
        return updated

    async def scenario():
        first = await chat.message("/schedule")
        routes = await click_label(first[0], "🚌 Автобус")
        assert "1/2" in routes.text
        routes = await click_label(routes, "Дальше ›")
        assert "2/2" in routes.text
        departures = await click_label(routes, "№74")
        assert "Выбери отправление" in departures.text
        trip = await click_label(departures, "14:00")
        assert "Рейс в 14:00" in trip.text and "14:05 · Татнефть Арена" in trip.text
        assert "06:05" not in trip.text
        last = await click_label(trip, "Дальше ›")
        assert "14:36 · Улица Г.Тукая" in last.text and "20:00" not in last.text
        departures = await click_label(last, "‹ Другой рейс")
        assert "20:00" in [b.text for row in departures.reply_markup.inline_keyboard for b in row]

    asyncio.run(scenario())


def test_free_text_schedule_by_stop_and_time(monkeypatch):
    chat = TelegramChat(monkeypatch)
    asked = []
    monkeypatch.setattr(
        telegram_adapter,
        "ask",
        lambda user_id, platform, text: asked.append((user_id, platform, text))
        or AgentResponse("Ответ агента"),
    )

    async def scenario():
        reply, = await chat.message("какой автобус приедет на остановку больница в 6:40")
        assert reply.text.startswith("Ответ агента")
        missing, = await chat.message("Какой автобус приедет на остановку Больница в 06:41?")
        assert missing.text.startswith("Ответ агента")
        incident, = await chat.message("Почему автобус не приедет на остановку Больница в 06:40?")
        assert incident.text.startswith("Ответ агента")

    asyncio.run(scenario())
    assert [item[2] for item in asked] == [
        "какой автобус приедет на остановку больница в 6:40",
        "Какой автобус приедет на остановку Больница в 06:41?",
        "Почему автобус не приедет на остановку Больница в 06:40?",
    ]
