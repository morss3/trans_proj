"""Общий интерфейс для адаптеров пассажирских мессенджеров."""

from typing import Protocol, TypeVar

Incoming = TypeVar("Incoming", contravariant=True)


class MessengerAdapter(Protocol[Incoming]):
    def get_user_id(self, message: Incoming) -> str: ...

    async def send_message(self, user_id: str, text: str) -> None: ...

    async def start_polling(self) -> None: ...

    async def close(self) -> None: ...


class DeliveryRateLimited(Exception):
    """Мессенджер отклонил отправку из-за ограничения частоты."""

    def __init__(self, retry_after: float):
        super().__init__(retry_after)
        self.retry_after = retry_after
