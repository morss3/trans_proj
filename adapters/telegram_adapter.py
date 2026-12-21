import asyncio
import logging
import os
from dataclasses import asdict

from aiogram import Bot, Dispatcher, F
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest, TelegramRetryAfter
from aiogram.filters import Command, CommandObject
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import SimpleEventIsolation
from aiogram.types import CallbackQuery, Message

import db
from adapters import telegram_menu as menu
from adapters.messenger import DeliveryRateLimited, MessengerAdapter
from adapters.passenger import parse_route_number, rate_reply, remember_reply
from adapters.subscriptions import (
    SETUP_PROMPT,
    SubscriptionDraft,
    confirmation_decision,
    prepare_personal_setup,
    save_personal_setup,
    subscription_reply,
)
from core import ask
from journeys import COMMANDS as JOURNEY_COMMANDS, reply_to_command as reply_to_journey_command
from journeys import JourneyError
from passenger_reports import REPORT_COMMANDS, reply_to_report_command

logger = logging.getLogger(__name__)


class RouteInput(StatesGroup):
    number = State()


class TripSetup(StatesGroup):
    preferences = State()
    confirmation = State()


async def show_screen(message: Message, screen: menu.Screen, *, edit: bool = False) -> None:
    options = {"parse_mode": ParseMode.HTML, "reply_markup": screen.keyboard}
    if edit:
        try:
            await message.edit_text(screen.text, **options)
        except TelegramBadRequest as error:
            description = str(error).lower()
            if "message is not modified" in description:
                return
            if "message can't be edited" not in description and "message to edit not found" not in description:
                raise
            await message.answer(screen.text, **options)
    else:
        await message.answer(screen.text, **options)
    for page in screen.extra_pages:
        await message.answer(page, parse_mode=ParseMode.HTML)


class TelegramAdapter(MessengerAdapter[Message | CallbackQuery]):
    def __init__(self):
        self.bot = Bot(token=os.getenv("TELEGRAM_BOT_KEY"))
        self.dp = Dispatcher(events_isolation=SimpleEventIsolation())
        self._register()

    def get_user_id(self, message: Message | CallbackQuery) -> str:
        if message.from_user is None:
            raise ValueError("В сообщении Telegram нет отправителя")
        return str(message.from_user.id)

    def _register(self):
        @self.dp.message(Command("start", "menu", "cancel"))
        async def home(message: Message, state: FSMContext):
            await state.clear()
            has_subscriptions = await asyncio.to_thread(
                db.list_subscriptions, self.get_user_id(message), "telegram"
            )
            await show_screen(message, menu.home(setup_prompt=not has_subscriptions))

        @self.dp.message(Command("setup"), F.from_user)
        async def setup_command(message: Message, state: FSMContext):
            await state.clear()
            await state.set_state(TripSetup.preferences)
            await message.answer(SETUP_PROMPT)

        @self.dp.message(Command("help"))
        async def help_command(message: Message, state: FSMContext):
            await state.clear()
            await show_screen(message, menu.help_screen())

        @self.dp.message(Command("delays"))
        async def delays_command(message: Message, state: FSMContext):
            await state.clear()
            await show_screen(message, await asyncio.to_thread(menu.delays))

        @self.dp.message(Command("schedule"))
        async def schedule_command(message: Message, state: FSMContext):
            await state.clear()
            await show_screen(message, menu.choose_transport("schedule"))

        @self.dp.message(Command(*REPORT_COMMANDS), F.from_user)
        async def report_command(message: Message):
            reply = await asyncio.to_thread(
                reply_to_report_command, self.get_user_id(message), "telegram", message.text or message.caption or "",
            )
            if reply is not None:
                await message.answer(reply, reply_markup=menu.keyboard([menu.home_button()]))

        @self.dp.message(Command(*JOURNEY_COMMANDS), F.from_user)
        async def journey_command(message: Message, state: FSMContext):
            await state.clear()
            reply = await asyncio.to_thread(
                reply_to_journey_command, self.get_user_id(message), "telegram", message.text or message.caption or "",
            )
            if reply:
                await message.answer(reply, reply_markup=menu.keyboard([menu.home_button()]))

        @self.dp.message(Command("subscribe", "unsubscribe", "my_subscriptions"), F.from_user)
        async def subscriptions_command(message: Message, command: CommandObject, state: FSMContext):
            await state.clear()
            user_id = int(self.get_user_id(message))
            if command.command == "my_subscriptions" or (command.command == "unsubscribe" and not command.args):
                await show_screen(message, await asyncio.to_thread(menu.subscriptions, user_id))
            elif command.command == "subscribe" and not command.args:
                await show_screen(message, menu.choose_transport("subscribe"))
            else:
                reply = await asyncio.to_thread(
                    subscription_reply, message.text or message.caption, str(user_id), "telegram"
                )
                await message.answer(
                    reply,
                    reply_markup=menu.keyboard(
                        [menu.button("🔔 Мои подписки", menu.Menu(action="subscriptions")), menu.home_button()],
                    ),
                )

        @self.dp.callback_query(menu.Menu.filter())
        async def navigate(callback: CallbackQuery, callback_data: menu.Menu, state: FSMContext):
            await callback.answer()
            if not isinstance(callback.message, Message):
                return

            await state.clear()
            action = callback_data.action
            if action == "home":
                screen = menu.home()
            elif action == "delays":
                screen = await asyncio.to_thread(menu.delays)
            elif action == "subscriptions":
                screen = await asyncio.to_thread(menu.subscriptions, callback.from_user.id)
            elif action == "question":
                screen = menu.question()
            elif action == "trips":
                reply = await asyncio.to_thread(reply_to_journey_command, callback.from_user.id, "telegram", "/trips")
                await callback.message.answer(reply, reply_markup=menu.keyboard([menu.home_button()]))
                return
            else:
                screen = menu.choose_transport(action)
            await show_screen(callback.message, screen, edit=True)

        @self.dp.callback_query(menu.Route.filter())
        @self.dp.callback_query(menu.RoutePage.filter())
        async def route(callback: CallbackQuery, callback_data: menu.Route | menu.RoutePage, state: FSMContext):
            await callback.answer()
            if not isinstance(callback.message, Message):
                return

            action, transport = callback_data.action, callback_data.transport
            number = callback_data.route if isinstance(callback_data, menu.Route) else None
            if number is None:
                await state.set_data({"action": action, "transport": transport})
                await state.set_state(RouteInput.number)
                page = callback_data.page if isinstance(callback_data, menu.RoutePage) else 0
                screen = await asyncio.to_thread(menu.choose_route, action, transport, page=page)
            else:
                await state.clear()
                screen = await asyncio.to_thread(
                    menu.route_result, action, transport, number, callback.from_user.id
                )
            await show_screen(callback.message, screen, edit=True)

        @self.dp.callback_query(menu.ScheduleDiagram.filter())
        @self.dp.callback_query(menu.DeparturePage.filter())
        @self.dp.callback_query(menu.ScheduleTrip.filter())
        async def schedule_diagram(
            callback: CallbackQuery,
            callback_data: menu.ScheduleDiagram | menu.DeparturePage | menu.ScheduleTrip,
            state: FSMContext,
        ):
            await callback.answer()
            if isinstance(callback.message, Message):
                await state.clear()
                screen = await asyncio.to_thread(
                    menu.schedule_diagram,
                    callback_data.transport,
                    callback_data.route,
                    page=callback_data.page,
                    start_time=callback_data.start_time if isinstance(callback_data, menu.ScheduleTrip) else None,
                )
                await show_screen(callback.message, screen, edit=True)

        @self.dp.callback_query(menu.SubscriptionPage.filter())
        async def subscription_page(
            callback: CallbackQuery, callback_data: menu.SubscriptionPage, state: FSMContext
        ):
            if callback_data.owner != callback.from_user.id:
                await callback.answer("Открой свои подписки через /my_subscriptions.", show_alert=True)
                return
            await callback.answer()
            if isinstance(callback.message, Message):
                await state.clear()
                screen = await asyncio.to_thread(
                    menu.subscriptions, callback.from_user.id, callback_data.page
                )
                await show_screen(callback.message, screen, edit=True)

        @self.dp.callback_query(menu.RemoveSubscription.filter())
        async def unsubscribe(
            callback: CallbackQuery, callback_data: menu.RemoveSubscription, state: FSMContext
        ):
            if callback_data.owner != callback.from_user.id:
                await callback.answer("Эта кнопка относится к подписке другого пользователя.", show_alert=True)
                return
            await callback.answer()
            if not isinstance(callback.message, Message):
                return
            await state.clear()
            user_id = callback.from_user.id
            removed = await asyncio.to_thread(
                db.remove_subscription, str(user_id), "telegram", callback_data.route,
                transport=callback_data.transport,
            )
            notice = "Подписка удалена." if removed else "Эта подписка уже удалена."
            screen = await asyncio.to_thread(menu.subscriptions, user_id, callback_data.page, notice)
            await show_screen(callback.message, screen, edit=True)

        @self.dp.message(RouteInput.number, F.text, F.from_user)
        async def typed_route(message: Message, state: FSMContext):
            number = parse_route_number(message.text)
            if number is None:
                await message.answer(
                    "Отправь номер маршрута, например 5.",
                    reply_markup=menu.keyboard([menu.home_button()]),
                )
                return
            data = await state.get_data()
            await state.clear()
            screen = await asyncio.to_thread(
                menu.route_result, data["action"], data["transport"], number, int(self.get_user_id(message))
            )
            await show_screen(message, screen)

        @self.dp.message(TripSetup.preferences, F.text, F.from_user)
        async def setup_preferences(message: Message, state: FSMContext):
            proposal, prompt = await asyncio.to_thread(
                prepare_personal_setup, message.text
            )
            if proposal is None:
                await message.answer(prompt)
                return
            await state.update_data(
                subscription_proposal=[asdict(item) for item in proposal]
            )
            await state.set_state(TripSetup.confirmation)
            await message.answer(prompt)

        @self.dp.message(TripSetup.confirmation, F.text, F.from_user)
        async def setup_confirmation(message: Message, state: FSMContext):
            decision = confirmation_decision(message.text)
            if decision is None:
                await message.answer("Ответь «да», чтобы сохранить, или «нет», чтобы отменить.")
                return
            if not decision:
                await state.clear()
                await message.answer("Настройка отменена.")
                return
            data = await state.get_data()
            proposal = [SubscriptionDraft.from_state(item) for item in data["subscription_proposal"]]
            try:
                saved_trips = await asyncio.to_thread(
                    save_personal_setup, self.get_user_id(message), "telegram", proposal
                )
            except JourneyError:
                await state.set_state(TripSetup.preferences)
                await message.answer("Рейс изменился в расписании. Повтори описание поездки, и я проверю его заново.")
                return
            await state.clear()
            notice = "Настройки поездок сохранены."
            if saved_trips:
                notice += " Поездки можно посмотреть через /trips, подписки через /my_subscriptions."
            await message.answer(notice)

        @self.dp.callback_query(menu.Rating.filter())
        async def rating(callback: CallbackQuery, callback_data: menu.Rating):
            notice = await asyncio.to_thread(
                rate_reply, callback_data.dialog_id, callback_data.score,
                self.get_user_id(callback), "telegram",
            )
            await callback.answer(notice)

        @self.dp.message(F.text, F.from_user)
        async def text(message: Message):
            markup = menu.keyboard([menu.home_button()])
            user_id = self.get_user_id(message)
            try:
                response = await asyncio.to_thread(ask, user_id, "telegram", message.text)
            except Exception as error:
                logger.warning(
                    "Не удалось ответить в Telegram (%s): %s",
                    type(error).__name__,
                    error,
                )
                await message.answer(
                    "Пока не удалось ответить. Попробуй ещё раз или выбери расписание в меню.",
                    reply_markup=markup,
                )
                return
            reply, dialog_id = await asyncio.to_thread(
                remember_reply, user_id, "telegram", message.text, response
            )
            if dialog_id is not None:
                markup = menu.rating_keyboard(dialog_id)
                reply += "\n\nОцени ответ от 1 до 5."
            for start in range(0, len(reply), 1900):
                end = start + 1900
                await message.answer(reply[start:end], reply_markup=markup if end >= len(reply) else None)

    async def send_message(self, user_id: str, text: str) -> None:
        try:
            await self.bot.send_message(
                chat_id=int(user_id), text=text, reply_markup=menu.keyboard([menu.home_button()])
            )
        except TelegramRetryAfter as error:
            raise DeliveryRateLimited(error.retry_after) from error

    async def close(self) -> None:
        await self.bot.session.close()

    async def start_polling(self) -> None:
        try:
            await self.bot.set_my_commands(menu.COMMANDS, request_timeout=8)
        except TelegramAPIError as error:
            logger.warning("Не удалось обновить команды Telegram (%s)", type(error).__name__)
        await self.dp.start_polling(self.bot, handle_signals=False)
