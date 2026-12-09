import asyncio
import os

from vkbottle.bot import Bot, Message

from core import ask
from adapters.subscriptions import subscription_reply


class VKAdapter:
    def __init__(self):
        self.bot = Bot(token=os.getenv("VK_TOKEN"))

        @self.bot.on.message(text="/start")
        async def start(m: Message):
            await m.answer("Привет! Напиши вопрос или /subscribe 5")

        @self.bot.on.message(regexp=r"^/(?:subscribe|unsubscribe|my_subscriptions)(?:\s|$)")
        async def subscriptions(m: Message):
            reply = await asyncio.to_thread(subscription_reply, m.text, str(m.from_id), "vk")
            await m.answer(reply)

        @self.bot.on.message()
        async def text(m: Message):
            if not m.text:
                return
            response = await asyncio.to_thread(ask, str(m.from_id), "vk", m.text)
            await m.answer(response.text)

    async def send_message(self, user_id: str, text: str) -> None:
        await self.bot.api.messages.send(user_id=int(user_id), message=text, random_id=0)

    async def close(self) -> None:
        await self.bot.api.http_client.close()

    async def start_polling(self) -> None:
        await self.bot.run_polling()
