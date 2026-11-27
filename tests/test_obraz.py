"""Тест сценария obraz: картинка без подписи, затем PDF с текстом выдачи в подписи.

Запуск: python3 tests/test_obraz.py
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
PDF = os.path.join(_tmp, "obraz.pdf")
Path(PDF).write_bytes(b"%PDF-1.4 fake")
os.environ.update({"DB_PATH": os.path.join(_tmp, "t.db"), "BOT_TOKEN": "dummy", "TEST_TELEGRAM_IDS": "111", "OBRAZ_PDF_FILE": PDF})

from aiogram.types import FSInputFile  # noqa: E402

import db  # noqa: E402
import engine  # noqa: E402
from scenarios import REGISTRY  # noqa: E402

SENT: list[tuple] = []


class FakeBot:
    member = "left"

    async def get_chat_member(self, chat, user_id):
        return type("M", (), {"status": FakeBot.member})()

    async def send_message(self, chat_id, text, reply_markup=None, **kw):
        SENT.append(("text", text, reply_markup))

    async def send_photo(self, chat_id, photo, caption=None, reply_markup=None, **kw):
        assert os.path.exists(photo.path), photo.path
        SENT.append(("photo", caption, reply_markup))

    async def send_document(self, chat_id, document, caption=None, reply_markup=None, **kw):
        kind = "document-id" if isinstance(document, str) else "document-upload"
        if kind == "document-upload":
            assert isinstance(document, FSInputFile) and document.filename.startswith("30_новогодних")
        SENT.append((kind, caption, reply_markup))
        return type("Msg", (), {"document": type("D", (), {"file_id": "FILEID-O"})()})()


class Msg:
    def __init__(self, bot, uid):
        self.bot, self.from_user, self.chat = bot, type("U", (), {"id": uid, "username": "u", "first_name": "N"})(), type("C", (), {"id": uid})()

    async def answer(self, text, reply_markup=None, **kw):
        await self.bot.send_message(self.chat.id, text, reply_markup=reply_markup)


class Cb:
    def __init__(self, bot, uid):
        self.bot, self.from_user, self.data = bot, type("U", (), {"id": uid})(), ""
        self.message = Msg(bot, uid)

    async def answer(self, text=None):
        pass


async def run() -> None:
    await db.init_db()
    bot = FakeBot()
    assert "obraz" in REGISTRY
    assert len(REGISTRY["obraz"]["delivery_text"]) <= 1024, "подпись к файлу - не длиннее 1024 знаков"

    await engine.handle_start(Msg(bot, 7), "obraz")
    assert SENT[-1][0] == "photo" and "Вы здесь за новогодними образами" in SENT[-1][1]
    SENT.clear()
    await engine.start_button_pressed(Cb(bot, 7), "obraz")
    assert not any(k.startswith("document") for k, *_ in SENT) and any("баш на баш" in (t or "") for _, t, _ in SENT)
    print("Приветствие с картинкой; без подписки файл не выдаётся - OK")

    FakeBot.member = "member"
    SENT.clear()
    await engine.recheck_subscription(Cb(bot, 7), "obraz")
    assert [s[0] for s in SENT] == ["photo", "document-upload"], SENT
    assert SENT[0][1] is None and SENT[0][2] is None, "картинка идёт без подписи и без кнопок"
    kind, caption, keyboard = SENT[1]
    assert caption.startswith("Файл ваш!") and caption == REGISTRY["obraz"]["delivery_text"], "текст - подписью к файлу"
    assert len(keyboard.inline_keyboard) == 1 and keyboard.inline_keyboard[0][0].text == "Все материалы"
    assert (await db.get_scenario_progress(7, "obraz"))["guide_sent_at"] is not None
    print("Картинка, затем PDF с текстом в подписи и кнопкой «Все материалы» - OK")

    SENT.clear()
    await engine.start_button_pressed(Cb(bot, 111), "obraz")
    docs = [s for s in SENT if s[0] == "document-id"]
    assert docs and docs[0][1].startswith("Файл ваш!") and docs[0][2] is not None, "по file_id подпись и кнопка не теряются"
    assert any("Раз вы дошли до этого материала" in (s[1] or "") for s in SENT), "тестовому - общее приглашение сразу"
    print("Повторная отправка по file_id сохраняет подпись и кнопку; клубное приглашение общее - OK")


asyncio.run(run())
