import asyncio
import logging
import os
from dataclasses import asdict
from sqlite3 import Error as SQLiteError

from pydantic import ValidationError
from vkbottle.bot import Bot, Message
from vkbottle.exception_factory import VKAPIError

import db
from adapters import vk_menu as menu
from adapters.messenger import DeliveryRateLimited, MessengerAdapter
from adapters.passenger import TRANSPORT_LABELS, parse_route_number, rate_reply, remember_reply
from subscription_days import describe_subscription
from adapters.subscriptions import (
    SETUP_PROMPT,
    SubscriptionDraft,
    confirmation_decision,
    prepare_personal_setup,
    save_personal_setup,
    subscription_reply,
)
from contract import TransportType
from core import ask
from journeys import COMMANDS as JOURNEY_COMMANDS, reply_to_command as reply_to_journey_command
from journeys import JourneyError
from passenger_reports import REPORT_COMMANDS, reply_to_report_command

logger = logging.getLogger(__name__)

VK_LIMIT_BACKOFF = {6: 1.0, 9: 5.0, 29: 5.0}
MENU_ACTIONS = {
    "/start": "home",
    "/menu": "home",
    "/cancel": "home",
    "/delays": "delays",
    "/schedule": "schedule",
    "/subscribe": "subscribe",
    "/setup": "setup",
    "/my_subscriptions": "subscriptions",
    "/unsubscribe": "subscriptions",
}


class VKAdapter(MessengerAdapter[Message]):
    def __init__(self):
        self.bot = Bot(token=os.getenv("VK_TOKEN"))
        self._route_inputs: dict[tuple[int, int], tuple[menu.Section, TransportType]] = {}
        self._setup_states: dict[tuple[int, int], dict] = {}

        @self.bot.on.message()
        async def message(m: Message):
            try:
                await self._handle_message(m)
            except SQLiteError as error:
                logger.warning("Не удалось прочитать данные бота ВК (%s)", type(error).__name__)
                await m.answer("Данные пока недоступны. Попробуй ещё раз.", keyboard=menu.home())

    def get_user_id(self, message: Message) -> str:
        return str(message.from_id)

    async def _handle_message(self, message: Message) -> None:
        key = (message.peer_id, message.from_id)
        payload = message.get_payload_json()
        if isinstance(payload, dict) and "transport_bot" in payload:
            try:
                action = menu.Action.model_validate(payload["transport_bot"])
            except ValidationError:
                await message.answer("Открой актуальное меню командой /menu.", keyboard=menu.home())
                return
            await self._handle_action(message, key, action)
            return

        text = (message.text or "").strip()
        if not text:
            return

        command, *args = text.split(maxsplit=1)
        if command.startswith("/") and command[1:].casefold() in REPORT_COMMANDS:
            reply = await asyncio.to_thread(reply_to_report_command, self.get_user_id(message), "vk", text)
            if reply is not None:
                await message.answer(reply, keyboard=menu.keyboard([menu.home_button()]))
        elif command.startswith("/") and command[1:].casefold() in JOURNEY_COMMANDS:
            self._route_inputs.pop(key, None)
            self._setup_states.pop(key, None)
            reply = await asyncio.to_thread(reply_to_journey_command, self.get_user_id(message), "vk", text)
            if reply:
                await message.answer(reply, keyboard=menu.keyboard([menu.home_button()]))
        elif command in {"/subscribe", "/unsubscribe"} and args:
            self._route_inputs.pop(key, None)
            reply = await asyncio.to_thread(subscription_reply, text, self.get_user_id(message), "vk")
            await message.answer(reply, keyboard=menu.subscriptions())
        elif command in MENU_ACTIONS:
            await self._handle_action(message, key, menu.Action(name=MENU_ACTIONS[command]))
        elif command == "/help":
            self._route_inputs.pop(key, None)
            await message.answer(
                "Выбери расписание, задержки или подписки в меню. "
                "Можно также написать вопрос о транспорте.",
                keyboard=menu.home(),
            )
        elif key in self._setup_states:
            await self._handle_setup(message, key, text)
        elif key in self._route_inputs:
            route = parse_route_number(text)
            if route is None:
                await message.answer("Отправь номер маршрута, например 5.", keyboard=menu.keyboard([menu.home_button()]))
                return
            section, transport = self._route_inputs.pop(key)
            await self._show_route(message, section, transport, route)
        else:
            await self._answer_question(message, text)

    async def _handle_action(
        self, message: Message, key: tuple[int, int], action: menu.Action
    ) -> None:
        user_id = self.get_user_id(message)
        if action.name == "rate":
            if action.dialog_id is not None and action.score is not None:
                notice = await asyncio.to_thread(rate_reply, action.dialog_id, action.score, user_id, "vk")
                await message.answer(notice)
            return

        self._route_inputs.pop(key, None)
        self._setup_states.pop(key, None)
        if action.name == "home":
            entries = await asyncio.to_thread(db.list_subscriptions, user_id, "vk")
            setup_note = "\n\nРасскажи о регулярных поездках командой /setup." if not entries else ""
            await message.answer(
                "🚌 Транспортный бот\n\nВыбери действие или напиши вопрос." + setup_note,
                keyboard=menu.home(),
            )
        elif action.name == "setup":
            self._setup_states[key] = {"phase": "preferences"}
            await message.answer(SETUP_PROMPT)
        elif action.name == "delays":
            incidents = await asyncio.to_thread(db.get_all_active_incidents)
            text = "\n".join(
                f"{TRANSPORT_LABELS[item.transport]} №{item.route} · {item.reason}" for item in incidents
            ) or "В реестре сейчас нет активных задержек."
            await message.answer(
                f"🚦 Задержки в городе\n\n{text}",
                keyboard=menu.keyboard([menu.button("Проверить маршрут", "route_delay"), menu.home_button()]),
            )
        elif action.name == "subscriptions":
            entries = await asyncio.to_thread(db.list_subscriptions, user_id, "vk")
            text = "\n".join(
                describe_subscription(item)
                for item in entries
            )
            await message.answer(f"🔔 Мои подписки\n\n{text or 'Подписок пока нет.'}", keyboard=menu.subscriptions())
        elif action.name == "question":
            await message.answer(
                "Напиши вопрос о транспорте или сообщи о происшествии. "
                "Например: «Вижу ДТП на Чистопольской». Статус сообщения — /status.",
                keyboard=menu.keyboard([menu.home_button()]),
            )
        elif action.name == "trips":
            reply = await asyncio.to_thread(reply_to_journey_command, user_id, "vk", "/trips")
            await message.answer(reply, keyboard=menu.keyboard([menu.home_button()]))
        elif action.transport is None:
            await message.answer(
                f"{menu.SECTION_TITLES[action.name]}\n\nВыбери вид транспорта.",
                keyboard=menu.choose_transport(action.name),
            )
        elif action.route is None:
            self._route_inputs[key] = (action.name, action.transport)
            text, markup = await asyncio.to_thread(
                menu.choose_route, action.name, action.transport, page=action.page,
            )
            await message.answer(text, keyboard=markup)
        else:
            await self._show_route(
                message, action.name, action.transport, action.route,
                page=action.page, start_time=action.start_time,
            )

    async def _handle_setup(self, message: Message, key: tuple[int, int], text: str) -> None:
        state = self._setup_states[key]
        if state["phase"] == "preferences":
            proposal, prompt = await asyncio.to_thread(prepare_personal_setup, text)
            if proposal is None:
                await message.answer(prompt)
                return
            state["phase"] = "confirmation"
            state["proposal"] = [asdict(item) for item in proposal]
            await message.answer(prompt)
            return

        decision = confirmation_decision(text)
        if decision is None:
            await message.answer("Ответь «да», чтобы сохранить, или «нет», чтобы отменить.")
            return
        self._setup_states.pop(key, None)
        if not decision:
            await message.answer("Настройка отменена.")
            return
        proposal = [SubscriptionDraft.from_state(item) for item in state["proposal"]]
        try:
            saved_trips = await asyncio.to_thread(
                save_personal_setup, str(message.from_id), "vk", proposal
            )
        except JourneyError:
            self._setup_states[key] = {"phase": "preferences"}
            await message.answer("Рейс изменился в расписании. Повтори описание поездки, и я проверю его заново.")
            return
        notice = "Настройки поездок сохранены."
        if saved_trips:
            notice += " Поездки можно посмотреть через /trips, подписки через /my_subscriptions."
        await message.answer(notice)

    async def _show_route(
        self, message: Message, action: menu.Section, transport: TransportType, route: int,
        *, page: int = 0, start_time: str | None = None,
    ) -> None:
        if action == "schedule":
            text, markup = await asyncio.to_thread(
                menu.schedule_diagram, transport, route, page=page, start_time=start_time,
            )
            await message.answer(text, keyboard=markup)
            return

        user_id = self.get_user_id(message)
        if action == "route_delay":
            incidents = await asyncio.to_thread(db.get_active_incidents, route, transport)
            text = "\n".join(item.reason for item in incidents) or "Активных задержек сейчас нет."
        elif action == "subscribe":
            added = await asyncio.to_thread(db.add_subscription, user_id, "vk", route, transport)
            text = "Подписка добавлена." if added else "Подписка на этот маршрут уже есть."
        else:
            removed = await asyncio.to_thread(db.remove_subscription, user_id, "vk", route, transport=transport)
            text = "Подписка удалена." if removed else "Подписка на этот маршрут не найдена."

        buttons = menu.subscriptions() if action in {"subscribe", "unsubscribe"} else menu.keyboard(
            [menu.button("‹ Выбрать маршрут", action, transport=transport), menu.home_button()]
        )
        await message.answer(f"{TRANSPORT_LABELS[transport]} №{route}\n\n{text}", keyboard=buttons)

    async def _answer_question(self, message: Message, text: str) -> None:
        user_id = self.get_user_id(message)
        try:
            response = await asyncio.to_thread(ask, user_id, "vk", text)
        except Exception as error:
            logger.warning(
                "Не удалось ответить в ВК (%s): %s",
                type(error).__name__,
                error,
            )
            await message.answer("Пока не удалось ответить. Попробуй ещё раз.", keyboard=menu.home())
            return
        reply, dialog_id = await asyncio.to_thread(remember_reply, user_id, "vk", text, response)
        if dialog_id is None:
            await message.answer(reply, keyboard=menu.keyboard([menu.home_button()]))
        else:
            await message.answer(
                reply + "\n\nОцени ответ от 1 до 5.", keyboard=menu.rating(dialog_id)
            )

    async def send_message(self, user_id: str, text: str) -> None:
        try:
            await self.bot.api.messages.send(
                user_id=int(user_id), message=text, random_id=0,
                keyboard=menu.keyboard([menu.home_button()]),
            )
        except VKAPIError as error:
            delay = VK_LIMIT_BACKOFF.get(error.code)
            if delay is None:
                raise
            raise DeliveryRateLimited(delay) from error

    async def close(self) -> None:
        await self.bot.api.http_client.close()

    async def start_polling(self) -> None:
        await self.bot.run_polling()
