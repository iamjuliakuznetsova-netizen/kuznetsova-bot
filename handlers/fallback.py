"""Любое сообщение, не пойманное командами. Подключается в main.py ПОСЛЕДНИМ
роутером, иначе перехватит /start и админские команды."""
from __future__ import annotations

from aiogram import F, Router
from aiogram.types import Message

import forwarding

router = Router(name="fallback")


@router.message(F.chat.type == "private", F.content_type.in_(forwarding.USER_CONTENT))
async def any_message(message: Message) -> None:
    # Человеку бот, как и раньше, не отвечает - только пересылает админу.
    await forwarding.forward_to_admins(message)
