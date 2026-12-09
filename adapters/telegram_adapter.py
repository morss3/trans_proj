import asyncio
import os

from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command
from aiogram.types import Message

from core import ask
from adapters.subscriptions import subscription_reply


class TelegramAdapter:
    def __init__(self):
        # Берем имя переменной из .env.example
        self.bot = Bot(token=os.getenv("TELEGRAM_BOT_KEY"))
        self.dp = Dispatcher()
        self._register()

    def _register(self):
        @self.dp.message(Command("start"))
        async def start(m: Message):
            await m.answer("Привет! Напиши вопрос или /subscribe 5")

        @self.dp.message(Command("subscribe", "unsubscribe", "my_subscriptions"), F.from_user)
        async def subscriptions(m: Message):
            reply = await asyncio.to_thread(
                subscription_reply, m.text or m.caption, str(m.from_user.id), "telegram"
            )
            await m.answer(reply)

        @self.dp.message(F.text, F.from_user)
        async def text(m: Message):
            response = await asyncio.to_thread(
                ask, str(m.from_user.id), "telegram", m.text
            )
            await m.answer(response.text)

    async def send_message(self, user_id: str, text: str) -> None:
        await self.bot.send_message(chat_id=int(user_id), text=text)

    async def close(self) -> None:
        await self.bot.session.close()

    async def start_polling(self) -> None:
        await self.dp.start_polling(self.bot)
