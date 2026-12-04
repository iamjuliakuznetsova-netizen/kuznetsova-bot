"""Тест пересылки сообщений админу. Апдейты идут через настоящий Dispatcher с
теми же роутерами и в том же порядке, что в main.py; в Telegram ничего не
уходит (подменена сессия).

Запуск: python3 tests/test_forwarding.py
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

_tmp = tempfile.mkdtemp()
os.environ.update({
    "DB_PATH": os.path.join(_tmp, "t.db"), "BOT_TOKEN": "123456:dummy",
    "ADMIN_TELEGRAM_IDS": "999", "TEST_TELEGRAM_IDS": "",
})

from aiogram import Bot, Dispatcher  # noqa: E402
from aiogram.client.session.base import BaseSession  # noqa: E402
from aiogram.types import Update  # noqa: E402

import db  # noqa: E402
import forwarding  # noqa: E402
from handlers import admin, start, subscription, fallback  # noqa: E402

CALLS: list = []
BROKEN: set[int] = set()


class FakeSession(BaseSession):
    async def make_request(self, bot, method, timeout=None):
        if getattr(method, "chat_id", None) in BROKEN:
            raise RuntimeError("admin blocked bot")
        CALLS.append(method)
        return None

    async def stream_content(self, *args, **kwargs):
        yield b""

    async def close(self):
        pass


bot = Bot(os.environ["BOT_TOKEN"], session=FakeSession())
dp = Dispatcher()
for module in (admin, start, subscription, fallback):  # порядок как в main.py
    dp.include_router(module.router)

_update_id = 0
STICKER = {"file_id": "a", "file_unique_id": "b", "type": "regular", "width": 1, "height": 1,
           "is_animated": False, "is_video": False}
PHOTO = [{"file_id": "p", "file_unique_id": "q", "width": 1, "height": 1}]


async def send(user_id: int, first_name: str = "u", username: str | None = None,
               chat_type: str = "private", **content) -> tuple[list, list]:
    """Возвращает (что ушло человеку, что ушло админу)."""
    global _update_id
    _update_id += 1
    CALLS.clear()
    message = {
        "message_id": _update_id, "date": 1_700_000_000,
        "chat": {"id": user_id, "type": chat_type},
        "from": {"id": user_id, "is_bot": False, "first_name": first_name, "username": username},
        **content,
    }
    if content.get("text", "").startswith("/"):
        command = content["text"].split()[0]
        message["entities"] = [{"type": "bot_command", "offset": 0, "length": len(command)}]
    await dp.feed_update(bot, Update.model_validate({"update_id": _update_id, "message": message}))
    own = [c for c in CALLS if c.chat_id == user_id]
    admin_side = [
        "FORWARD" if type(c).__name__ == "ForwardMessage" else c.text
        for c in CALLS if c.chat_id == 999 and user_id != 999
    ]
    return own, admin_side


async def run() -> None:
    await db.init_db()
    await db.ensure_user(11, "anna", "Анна")
    await db.ensure_scenario_progress(11, "mishka")
    await db.mark_guide_sent(11, "mishka")
    await db.ensure_scenario_progress(11, "domen")

    own, got = await send(11, first_name="Анна <3", username="anna", text="не открывается")
    assert own == [], "человеку бот не отвечает, как и раньше"
    assert len(got) == 2 and got[1] == "FORWARD", got
    assert "Анна &lt;3" in got[0] and "@anna" in got[0], got
    assert "Получено: «50 слов для ChatGPT: мишка в любом материале»" in got[0], got
    assert "Открыто, но не получено: «domen»" in got[0], got
    assert (await send(11, sticker=STICKER))[1] == ["FORWARD"]
    assert (await send(11, photo=PHOTO))[1] == ["FORWARD"]
    print("Сообщения пересылаются, шапка с материалами и без повтора - OK")

    _, got = await send(22, text="ДОМЕН")
    assert "Материалы в боте не открывались." in got[0] and got[1] == "FORWARD", got
    print("Незнакомый человек тоже пересылается - OK")

    pinned = {"message_id": 1, "date": 1_700_000_000, "chat": {"id": 11, "type": "private"}, "text": "x"}
    assert (await send(11, pinned_message=pinned))[1] == []
    assert (await send(11, chat_type="supergroup", text="в группе"))[1] == []
    assert (await send(11, text="/start nosuch"))[1] == []
    own, _ = await send(999, text="/broadcast")
    assert own and "Использование" in own[0].text, "команды админа не перехватываются"
    print("/start, команды, группы и служебные события не пересылаются - OK")

    BROKEN.add(999)
    await send(33, text="ау")
    BROKEN.clear()
    assert forwarding._last_header is None
    assert len((await send(33, text="ау"))[1]) == 2
    print("Сбой пересылки не роняет бота, шапка повторяется - OK")


asyncio.run(run())
print("OK - все проверки пересылки прошли")
