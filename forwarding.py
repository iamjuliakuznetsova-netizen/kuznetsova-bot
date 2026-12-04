"""Пересылка админу того, что люди пишут боту: короткая шапка "кто это и что у
него в боте", следом само сообщение. Ответить через бота нельзя, только
напрямую человеку.

Ошибки только логируются: пересылка не должна ломать ответ самому человеку.
"""
from __future__ import annotations

import asyncio
import html
import logging
import time

from aiogram.enums import ContentType
from aiogram.types import Message, User

import db
from config import ADMIN_TELEGRAM_IDS
from scenarios import REGISTRY

logger = logging.getLogger(__name__)

# Только то, что человек отправил сам. Служебные события (например,
# "закрепил сообщение") сюда не входят.
USER_CONTENT = {
    ContentType.TEXT, ContentType.PHOTO, ContentType.VIDEO, ContentType.VIDEO_NOTE,
    ContentType.VOICE, ContentType.AUDIO, ContentType.DOCUMENT, ContentType.STICKER,
    ContentType.ANIMATION, ContentType.CONTACT, ContentType.LOCATION,
}

# Шапку не повторяем перед каждым сообщением того же человека, пока в разговор
# не вклинился кто-то другой и не прошло столько секунд.
HEADER_REPEAT_SECONDS = 600
_last_header: tuple[int, float] | None = None
_lock: asyncio.Lock | None = None  # создаётся при первом сообщении, уже внутри event loop


async def forward_to_admins(message: Message) -> None:
    global _lock
    if message.chat.type != "private" or message.from_user is None:
        return
    if _lock is None:
        _lock = asyncio.Lock()
    try:
        # Сообщения альбома обрабатываются параллельно - без очереди они могли
        # бы прийти раньше своей шапки.
        async with _lock:
            await _forward_locked(message)
    except Exception:
        logger.exception("Не удалось переслать админу сообщение (user_id=%s)", message.from_user.id)


async def _forward_locked(message: Message) -> None:
    global _last_header
    user = message.from_user
    now = time.monotonic()
    last = _last_header
    header = None
    if last is None or last[0] != user.id or now - last[1] >= HEADER_REPEAT_SECONDS:
        header = await _header(user)

    for admin_id in ADMIN_TELEGRAM_IDS:
        try:
            if header:
                await message.bot.send_message(admin_id, header, parse_mode="HTML")
                _last_header = (user.id, now)
            await message.bot.forward_message(admin_id, message.chat.id, message.message_id)
        except Exception:
            _last_header = None  # в следующий раз шапку повторить
            logger.exception("Не удалось переслать админу %s сообщение (user_id=%s)", admin_id, user.id)


async def _header(user: User) -> str:
    name = f'<a href="tg://user?id={user.id}">{html.escape(user.full_name)}</a>'
    if user.username:
        name += f" @{user.username}"
    lines = ["💬 Сообщение в бота", f"От: {name}", f"telegram_id: <code>{user.id}</code>", ""]
    lines += await _status_lines(user.id)
    lines += ["", "Ответ здесь, в боте, человеку не уйдёт: нажмите на имя и напишите напрямую."]
    return "\n".join(lines)


def _names(keys: list[str]) -> str:
    return ", ".join(
        f"«{html.escape(REGISTRY.get(key, {}).get('product_name') or key)}»" for key in keys
    )


async def _status_lines(telegram_id: int) -> list[str]:
    rows = await db.user_progress(telegram_id)
    got = [row["scenario"] for row in rows if row["guide_sent_at"]]
    not_got = [row["scenario"] for row in rows if not row["guide_sent_at"]]
    lines = []
    if got:
        lines.append(f"Получено: {_names(got)}")
    if not_got:
        lines.append(f"Открыто, но не получено: {_names(not_got)}")
    return lines or ["Материалы в боте не открывались."]
