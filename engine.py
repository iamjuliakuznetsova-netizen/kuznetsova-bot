from __future__ import annotations

import asyncio
import logging
import os
from datetime import datetime, timedelta, timezone

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.types import (
    CallbackQuery,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    WebAppInfo,
)

import db
import subscription_audit
from config import KLOD_KLUB_URL, MAIN_CHANNEL, TEST_TELEGRAM_IDS, VITRINA_URL
from scenarios import REGISTRY

logger = logging.getLogger(__name__)

UNKNOWN_SCENARIO_TEXT = "Кажется, эта ссылка уже не работает. Напишите нам, поможем разобраться."

SUBSCRIBE_PROMPT_TEXT = (
    "Гайд полностью бесплатный - пользуйтесь сколько нужно, никаких скрытых счетов через "
    "полгода. Но раз я не жадная, давайте баш на баш: подпишитесь на канал, там ещё в разы "
    "больше по контенту и нейросетям, и жмите «Готово»."
)
FILE_UNAVAILABLE_TEXT = "Файл сейчас недоступен - это наша техническая заминка, не ваша. Нажмите «Старт» ещё раз чуть позже."
SUBSCRIBE_RETRY_TEXT = "Пока не вижу подписку. Может, Telegram притормозил, может - вы. Загляните в канал ещё раз и жмите «Готово»."

CLUB_INVITE_TEXT = (
    "Раз вы дошли до этого материала, вам явно не всё равно, как делать контент и "
    "вести канал проще - будем считать, это теперь официально ваша тема. \n"
    "У меня есть отдельный закрытый канал, Клод-клуб: там про нейросети и рабочие "
    "способы ускорять контент, без охов-ахов вокруг очередной новинки и без беготни "
    "по десяткам чужих постов и уроков. \n"
    "Загляните, дальше сами решите."
)
CLUB_INVITE_IMAGE = "assets/klodklub_default.png"
CLUB_INVITE_BUTTON = "Посмотреть Клод-клуб"
CLUB_INVITE_DELAY_MINUTES = 20
CLUB_INVITE_POLL_SECONDS = 60


async def safe_answer(callback: CallbackQuery, text: str | None = None) -> None:
    """Ответить на callback, не давая сбою помешать основной логике.

    Если "квиток" нажатия успел устареть (например, из-за сетевой задержки
    до Telegram), Telegram отвечает ошибкой - но само нажатие всё равно
    нужно обработать (проверить подписку, выдать материал и т.д.), а не
    прерывать выполнение на этом техническом шаге.
    """
    try:
        await callback.answer(text)
    except TelegramBadRequest as error:
        logger.warning("Не удалось ответить на callback %r: %s", callback.data, error)


def _channel_url(channel: str) -> str:
    if channel.startswith("http"):
        return channel
    return f"https://t.me/{channel.lstrip('@')}"


async def _send_message(bot: Bot, chat_id: int, text: str, image: str | None = None, reply_markup=None) -> None:
    if image and not os.path.exists(image):
        # Картинки у сценариев необязательны: пока файл не положили в assets/,
        # шлём то же сообщение текстом, а не падаем (иначе человек остался бы
        # без материала, а приглашение в Клод-клуб повторялось бы вечно).
        logger.warning("Файл картинки %s не найден - отправляю сообщение без неё", image)
        image = None
    if image:
        await bot.send_photo(chat_id, FSInputFile(image), caption=text, reply_markup=reply_markup)
    else:
        await bot.send_message(chat_id, text, reply_markup=reply_markup)


async def handle_start(message: Message, scenario_key: str | None) -> None:
    user = message.from_user
    await db.ensure_user(user.id, user.username, user.first_name)

    scenario = REGISTRY.get(scenario_key) if scenario_key else None
    if scenario is None:
        logger.warning("Неизвестный параметр /start: %r (user_id=%s)", scenario_key, user.id)
        await message.answer(UNKNOWN_SCENARIO_TEXT)
        return

    await db.ensure_scenario_progress(user.id, scenario["key"])
    await _show_welcome(message, scenario)


async def _show_welcome(message: Message, scenario: dict) -> None:
    keyboard = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=scenario["start_button"], callback_data=f"eng:go:{scenario['key']}")]
        ]
    )
    await _send_message(
        message.bot,
        message.chat.id,
        scenario["welcome_text"],
        image=scenario.get("welcome_image"),
        reply_markup=keyboard,
    )


async def start_button_pressed(callback: CallbackQuery, scenario_key: str) -> None:
    scenario = REGISTRY.get(scenario_key)
    if scenario is None:
        logger.warning(
            "Неизвестный сценарий в callback: %r (user_id=%s)", scenario_key, callback.from_user.id
        )
        await callback.message.answer(UNKNOWN_SCENARIO_TEXT)
        return

    if scenario["require_subscription"] and not await _is_subscribed_now(callback.bot, callback.from_user.id):
        await _ask_subscription(callback.message, scenario)
        return

    await _deliver(callback.bot, callback.message.chat.id, callback.from_user.id, scenario)


async def _ask_subscription(message: Message, scenario: dict) -> None:
    keyboard = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="Подписаться", url=_channel_url(MAIN_CHANNEL))],
            [InlineKeyboardButton(text="Готово", callback_data=f"eng:sub:{scenario['key']}")],
        ]
    )
    await message.answer(SUBSCRIBE_PROMPT_TEXT, reply_markup=keyboard)


async def recheck_subscription(callback: CallbackQuery, scenario_key: str) -> None:
    scenario = REGISTRY.get(scenario_key)
    if scenario is None:
        logger.warning(
            "Неизвестный сценарий в callback: %r (user_id=%s)", scenario_key, callback.from_user.id
        )
        await callback.message.answer(UNKNOWN_SCENARIO_TEXT)
        return

    user_id = callback.from_user.id
    if await _is_subscribed_now(callback.bot, user_id):
        await _deliver(callback.bot, callback.message.chat.id, user_id, scenario)
    else:
        await callback.message.answer(SUBSCRIBE_RETRY_TEXT)


async def _is_subscribed_now(bot: Bot, user_id: int) -> bool:
    """Подписан ли человек на канал прямо сейчас (а не "был подписан когда-то").

    Раньше подписка проверялась один раз и запоминалась навсегда, так что
    отписавшийся человек получал следующие гайды без подписки. Теперь проверяем
    при каждом нажатии. Если Telegram не ответил (сетевой сбой, бот потерял
    права в канале) - пропускаем человека: лучше выдать гайд, чем отказать
    настоящему подписчику из-за чужой ошибки."""
    state = await subscription_audit.check_subscription(bot, user_id)
    if state is None:
        logger.warning("Подписку %s проверить не удалось - пропускаем без проверки", user_id)
        return True
    if state:
        await db.mark_subscribed(user_id)
    return state


def _delivery_keyboard(scenario: dict) -> InlineKeyboardMarkup:
    rows = []
    if scenario.get("guide_url_env"):
        guide_url = os.getenv(scenario["guide_url_env"]) or scenario.get("guide_url_placeholder", "")
        rows.append([InlineKeyboardButton(text=scenario.get("delivery_button_text", "Забрать"), url=guide_url)])
    rows.append([InlineKeyboardButton(text="Все материалы", web_app=WebAppInfo(url=VITRINA_URL))])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _delivery_file_path(scenario: dict) -> str | None:
    """Путь к файлу выдачи (если сценарий выдаёт файл, а не ссылку) или None,
    если файл не задан/не найден. Сами файлы лежат только на сервере, не в
    git: репозиторий публичный, и файл можно было бы скачать мимо подписки."""
    env_name = scenario.get("delivery_file_env")
    if not env_name:
        return None
    path = os.getenv(env_name, "")
    return path if path and os.path.isfile(path) else None


async def _send_document(
    bot: Bot, chat_id: int, path: str, filename: str | None = None, caption: str | None = None, reply_markup=None
) -> None:
    """Отправить файл. Первый раз - загрузкой, дальше по file_id из базы:
    это мгновенно и не зависит от нестабильной сети при загрузке. Ключ кэша
    включает размер и время изменения - заменили файл, загрузится заново."""
    stat = os.stat(path)
    cache_key = f"{path}:{stat.st_size}:{int(stat.st_mtime)}"

    file_id = await db.get_file_id(cache_key)
    if file_id:
        try:
            await bot.send_document(chat_id, file_id, caption=caption, reply_markup=reply_markup)
            return
        except TelegramBadRequest:
            logger.warning("Сохранённый file_id для %s не подошёл - загружаю файл заново", path)

    message = await bot.send_document(
        chat_id, FSInputFile(path, filename=filename), caption=caption, reply_markup=reply_markup, request_timeout=120
    )
    if message is not None and getattr(message, "document", None):
        await db.save_file_id(cache_key, message.document.file_id)


async def _deliver(bot: Bot, chat_id: int, user_id: int, scenario: dict) -> None:
    scenario_key = scenario["key"]
    is_test_user = user_id in TEST_TELEGRAM_IDS
    await db.ensure_scenario_progress(user_id, scenario_key)
    progress = await db.get_scenario_progress(user_id, scenario_key)

    if progress["guide_sent_at"] is None or is_test_user:
        file_path = _delivery_file_path(scenario)
        if scenario.get("delivery_file_env") and file_path is None:
            # Файл не лежит на месте - не шлём "файл ваш" без файла и не
            # помечаем выдачу состоявшейся, чтобы повторное нажатие сработало.
            logger.error("Файл выдачи сценария %s не найден (переменная %s)", scenario_key, scenario["delivery_file_env"])
            await bot.send_message(chat_id, FILE_UNAVAILABLE_TEXT)
            return

        if file_path is not None and scenario.get("delivery_text_as_file_caption"):
            # Текст выдачи - подписью к самому файлу; картинка (если есть)
            # идёт перед ним без подписи.
            image = scenario.get("delivery_image")
            if image and os.path.exists(image):
                await bot.send_photo(chat_id, FSInputFile(image))
            await _send_document(
                bot,
                chat_id,
                file_path,
                scenario.get("delivery_file_name"),
                caption=scenario["delivery_text"],
                reply_markup=_delivery_keyboard(scenario),
            )
        else:
            await _send_message(
                bot,
                chat_id,
                scenario["delivery_text"],
                image=scenario.get("delivery_image"),
                reply_markup=_delivery_keyboard(scenario),
            )
            if file_path is not None:
                await _send_document(bot, chat_id, file_path, scenario.get("delivery_file_name"))
        await db.mark_guide_sent(user_id, scenario_key)

    # Обычным пользователям приглашение в Клод-клуб шлёт фоновая рассылка
    # club_invite_scheduler через CLUB_INVITE_DELAY_MINUTES после выдачи гайда
    # (см. main.py) - так задержка переживает перезапуск бота. Тестовым
    # аккаунтам (TEST_TELEGRAM_IDS) шлём сразу, для удобства проверки.
    if scenario.get("offer_klod_klub") and is_test_user:
        await _send_klod_klub_invite(bot, chat_id, user_id, scenario)


async def _send_klod_klub_invite(bot: Bot, chat_id: int, user_id: int, scenario: dict) -> None:
    text = scenario.get("klod_klub_text", CLUB_INVITE_TEXT)
    image = scenario.get("klod_klub_image", CLUB_INVITE_IMAGE)
    keyboard = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=CLUB_INVITE_BUTTON, url=KLOD_KLUB_URL)]])
    await _send_message(bot, chat_id, text, image=image, reply_markup=keyboard)
    await db.mark_club_invite_sent(user_id, scenario["key"])


async def club_invite_scheduler(bot: Bot) -> None:
    """Фоновая задача: раз в минуту проверяет базу и шлёт отложенные приглашения
    в Клод-клуб тем, кому гайд выдан больше CLUB_INVITE_DELAY_MINUTES назад."""
    while True:
        try:
            await _process_pending_club_invites(bot)
        except Exception:
            logger.exception("Ошибка в фоновой рассылке приглашений в Клод-клуб")
        await asyncio.sleep(CLUB_INVITE_POLL_SECONDS)


async def _process_pending_club_invites(bot: Bot) -> None:
    cutoff = (datetime.now(timezone.utc) - timedelta(minutes=CLUB_INVITE_DELAY_MINUTES)).isoformat()
    for row in await db.get_pending_club_invites(cutoff):
        scenario = REGISTRY.get(row["scenario"])
        if scenario is None or not scenario.get("offer_klod_klub"):
            continue
        user_id = row["telegram_id"]
        try:
            await _send_klod_klub_invite(bot, user_id, user_id, scenario)
        except TelegramForbiddenError:
            # Человек заблокировал бота - писать некому. Закрываем запись, иначе
            # он вечно стоит первым в очереди, сбой обрывает весь цикл и
            # приглашения не получают все, кто за ним (так было 4-6.10.2026).
            logger.info("Пользователь %s заблокировал бота, приглашение не отправлено", user_id)
            await db.mark_club_invite_sent(user_id, row["scenario"])
        except Exception:
            logger.exception("Не удалось отправить приглашение пользователю %s", user_id)
