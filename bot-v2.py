import asyncio
import logging
import os
from datetime import datetime, timedelta
import aiosqlite
from aiogram import Bot, Dispatcher, F, Router
from aiogram.filters import CommandStart, Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    Message,
    CallbackQuery,
    InlineKeyboardMarkup,
    InlineKeyboardButton,
    BusinessConnection,
    LabeledPrice,
    PreCheckoutQuery,
)

# ================= НАСТРОЙКИ =================
BOT_TOKEN = os.getenv("BOT_TOKEN", "")
ADMIN_ID = int(os.getenv("ADMIN_ID", "6323092696"))
SUB_PRICE_STARS = 25  # Цена подписки за 30 дней в Звездах
TRIAL_DAYS = 3  # Бесплатный пробный период (дней)
DB_PATH = "database.db"
# =============================================

logging.basicConfig(level=logging.INFO)
bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()
router = Router()
dp.include_router(router)


class BotStates(StatesGroup):
    waiting_for_text = State()
    waiting_for_question = State()


# --- БАЗА ДАННЫХ ---
async def init_db():
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                username TEXT,
                connection_id TEXT,
                reply_text TEXT DEFAULT 'Здравствуйте! Сейчас я занят, отвечу вам как можно скорее.',
                is_active INTEGER DEFAULT 1,
                sub_until TEXT,
                trial_used INTEGER DEFAULT 0,
                btn_urgent INTEGER DEFAULT 1,
                btn_question INTEGER DEFAULT 1
            )
        """)
        # Мягкая миграция колонок, если база уже была создана в прошлой версии
        columns = [
            ("username", "TEXT"),
            ("btn_urgent", "INTEGER DEFAULT 1"),
            ("btn_question", "INTEGER DEFAULT 1"),
        ]
        for col_name, col_type in columns:
            try:
                await db.execute(f"ALTER TABLE users ADD COLUMN {col_name} {col_type}")
            except Exception:
                pass
        await db.commit()


async def get_user(user_id: int, username: str | None = None):
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)) as cursor:
            row = await cursor.fetchone()
            if not row:
                await db.execute(
                    "INSERT INTO users (user_id, username) VALUES (?, ?)",
                    (user_id, username),
                )
                await db.commit()
                async with db.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)) as c2:
                    row = await c2.fetchone()
            elif username and row["username"] != username:
                await db.execute(
                    "UPDATE users SET username = ? WHERE user_id = ?",
                    (username, user_id),
                )
                await db.commit()
                async with db.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)) as c2:
                    row = await c2.fetchone()
            return dict(row)


def is_sub_active(user: dict) -> bool:
    if not user.get("sub_until"):
        return False
    try:
        until = datetime.fromisoformat(user["sub_until"])
        return until > datetime.now()
    except ValueError:
        return False


# --- КЛАВИАТУРЫ ---
def get_main_kb(user: dict) -> InlineKeyboardMarkup:
    status_btn = "🟢 Автоответчик: ВКЛ" if user["is_active"] else "🔴 Автоответчик: ВЫКЛ"
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✏️ Изменить текст ответа", callback_data="edit_text")],
        [InlineKeyboardButton(text="🔘 Функциональные кнопки", callback_data="func_buttons_menu")],
        [InlineKeyboardButton(text=status_btn, callback_data="toggle_active")],
        [InlineKeyboardButton(text=f"⭐ Продлить подписку ({SUB_PRICE_STARS} Stars)", callback_data="buy_sub")],
        [InlineKeyboardButton(text="🔄 Обновить статус", callback_data="refresh_menu")],
    ])


def get_func_buttons_kb(user: dict) -> InlineKeyboardMarkup:
    urgent_state = "✅ ВКЛ" if user.get("btn_urgent", 1) else "❌ ВЫКЛ"
    question_state = "✅ ВКЛ" if user.get("btn_question", 1) else "❌ ВЫКЛ"
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=f"🚨 Экстренный вызов: {urgent_state}", callback_data="toggle_btn_urgent")],
        [InlineKeyboardButton(text=f"❓ Задать вопрос: {question_state}", callback_data="toggle_btn_question")],
        [InlineKeyboardButton(text="⬅️ Назад в меню", callback_data="refresh_menu")],
    ])


def build_reply_kb(user: dict, bot_username: str) -> InlineKeyboardMarkup | None:
    buttons = []
    owner_id = user["user_id"]
    if user.get("btn_urgent", 1):
        buttons.append([
            InlineKeyboardButton(
                text="🚨 Экстренный вызов",
                url=f"https://t.me/{bot_username}?start=urgent_{owner_id}",
            )
        ])
    if user.get("btn_question", 1):
        buttons.append([
            InlineKeyboardButton(
                text="❓ Задать вопрос",
                url=f"https://t.me/{bot_username}?start=question_{owner_id}",
            )
        ])
    return InlineKeyboardMarkup(inline_keyboard=buttons) if buttons else None


def format_menu_text(user: dict) -> str:
    conn_status = "✅ Подключен" if user.get("connection_id") else "❌ Не подключен"
    if is_sub_active(user):
        until_dt = datetime.fromisoformat(user["sub_until"]).strftime("%d.%m.%Y %H:%M")
        sub_status = f"✅ Активна до <b>{until_dt}</b>"
    else:
        sub_status = "❌ Не активна (оплатите подписку или подключите бота для теста)"

    urgent_txt = "ВКЛ" if user.get("btn_urgent", 1) else "ВЫКЛ"
    question_txt = "ВКЛ" if user.get("btn_question", 1) else "ВЫКЛ"

    return (
        "🤖 <b>Панель управления автоответчиком</b>\n\n"
        f"🔗 <b>Telegram Business:</b> {conn_status}\n"
        f"💳 <b>Подписка:</b> {sub_status}\n"
        f"🔘 <b>Кнопки под ответом:</b> Вызов ({urgent_txt}) | Вопрос ({question_txt})\n\n"
        f"💬 <b>Ваш текущий текст:</b>\n<code>{user['reply_text']}</code>\n\n"
        "<i>Чтобы подключить бота: Настройки Telegram → Telegram Business → Чат-боты → выберите этого бота.</i>"
    )


def format_sender_tag(from_user) -> str:
    if from_user.username:
        return f"@{from_user.username}"
    return f'<a href="tg://user?id={from_user.id}">{from_user.full_name}</a>'


# --- ЛИЧНЫЙ КАБИНЕТ И ОБРАБОТКА ПЕРЕХОДОВ ПО КНОПКАМ ---
@router.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext):
    await state.clear()
    args = message.text.split(maxsplit=1)
    payload = args[1].strip() if len(args) > 1 else ""

    # 1. Собеседник нажал "Экстренный вызов" под автоответом
    if payload.startswith("urgent_"):
        try:
            owner_id = int(payload.split("_", 1)[1])
        except ValueError:
            await message.answer("❌ Неверная ссылка вызова.")
            return

        if owner_id == message.from_user.id:
            await message.answer("ℹ️ Вы не можете сделать экстренный вызов самому себе.")
            return

        owner = await get_user(owner_id)
        if not owner.get("btn_urgent", 1):
            await message.answer("❌ Владелец отключил функцию экстренного вызова.")
            return

        target_label = f"@{owner['username']}" if owner.get("username") else "пользователя"
        status_msg = await message.answer(f"⏳ Вызываем {target_label}...")

        sender_tag = format_sender_tag(message.from_user)
        try:
            await bot.send_message(
                owner_id,
                f"🚨 <b>СРОЧНЫЙ ВЫЗОВ!</b>\nВас вызывает {sender_tag}! Зайдите в личные сообщения.",
                parse_mode="HTML",
            )
            await status_msg.edit_text("✅ Успешно вызван!")
        except Exception:
            await status_msg.edit_text("❌ Не удалось доставить вызов (пользователь заблокировал бота).")
        return

    # 2. Собеседник нажал "Задать вопрос" под автоответом
    if payload.startswith("question_"):
        try:
            owner_id = int(payload.split("_", 1)[1])
        except ValueError:
            await message.answer("❌ Неверная ссылка для вопроса.")
            return

        if owner_id == message.from_user.id:
            await message.answer("ℹ️ Вы не можете отправить вопрос самому себе.")
            return

        owner = await get_user(owner_id)
        if not owner.get("btn_question", 1):
            await message.answer("❌ Владелец отключил прием вопросов через бота.")
            return

        await state.set_state(BotStates.waiting_for_question)
        await state.update_data(target_owner_id=owner_id)
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="❌ Отмена", callback_data="cancel_question")]
        ])
        await message.answer(
            "❓ <b>Напишите ваш вопрос следующим сообщением</b> — бот моментально передаст его владельцу:",
            reply_markup=kb,
            parse_mode="HTML",
        )
        return

    # 3. Обычный запуск личного кабинета
    user = await get_user(message.from_user.id, message.from_user.username)
    await message.answer(format_menu_text(user), reply_markup=get_main_kb(user), parse_mode="HTML")


@router.callback_query(F.data == "cancel_question")
async def cb_cancel_question(call: CallbackQuery, state: FSMContext):
    await state.clear()
    await call.message.edit_text("❌ Отправка вопроса отменена.")
    await call.answer()


@router.message(BotStates.waiting_for_question)
async def process_question(message: Message, state: FSMContext):
    data = await state.get_data()
    owner_id = data.get("target_owner_id")
    await state.clear()

    if not owner_id:
        await message.answer("❌ Ошибка получателя. Попробуйте нажать кнопку под сообщением еще раз.")
        return

    sender_tag = format_sender_tag(message.from_user)
    text_body = message.text or message.caption or "[Медиа-сообщение]"

    try:
        await bot.send_message(
            owner_id,
            f"❓ <b>Новый вопрос через автоответчик!</b>\nОт: {sender_tag}\n\n💬 <b>Вопрос:</b>\n{text_body}",
            parse_mode="HTML",
        )
        await message.answer("✅ Ваш вопрос успешно отправлен!")
    except Exception:
        await message.answer("❌ Не удалось отправить вопрос (пользователь заблокировал бота).")


@router.callback_query(F.data == "refresh_menu")
async def cb_refresh(call: CallbackQuery):
    user = await get_user(call.from_user.id, call.from_user.username)
    try:
        await call.message.edit_text(format_menu_text(user), reply_markup=get_main_kb(user), parse_mode="HTML")
    except Exception:
        pass
    await call.answer("Обновлено")


@router.callback_query(F.data == "func_buttons_menu")
async def cb_func_buttons_menu(call: CallbackQuery):
    user = await get_user(call.from_user.id, call.from_user.username)
    text = (
        "🔘 <b>Настройка функциональных кнопок</b>\n\n"
        "Эти кнопки будут прикрепляться прямо под вашим текстом автоответчика в личных чатах:\n\n"
        "🚨 <b>Экстренный вызов</b> — собеседник нажимает кнопку, и вам моментально приходит срочное уведомление от бота.\n"
        "❓ <b>Задать вопрос</b> — собеседник пишет свой вопрос в бота, и он пересылается вам в личку."
    )
    await call.message.edit_text(text, reply_markup=get_func_buttons_kb(user), parse_mode="HTML")
    await call.answer()


@router.callback_query(F.data == "toggle_btn_urgent")
async def cb_toggle_urgent(call: CallbackQuery):
    user = await get_user(call.from_user.id, call.from_user.username)
    new_val = 0 if user.get("btn_urgent", 1) else 1
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("UPDATE users SET btn_urgent = ? WHERE user_id = ?", (new_val, call.from_user.id))
        await db.commit()
    user["btn_urgent"] = new_val
    await call.message.edit_reply_markup(reply_markup=get_func_buttons_kb(user))
    await call.answer("Настройка кнопки вызова изменена")


@router.callback_query(F.data == "toggle_btn_question")
async def cb_toggle_question(call: CallbackQuery):
    user = await get_user(call.from_user.id, call.from_user.username)
    new_val = 0 if user.get("btn_question", 1) else 1
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("UPDATE users SET btn_question = ? WHERE user_id = ?", (new_val, call.from_user.id))
        await db.commit()
    user["btn_question"] = new_val
    await call.message.edit_reply_markup(reply_markup=get_func_buttons_kb(user))
    await call.answer("Настройка кнопки вопроса изменена")


@router.callback_query(F.data == "toggle_active")
async def cb_toggle(call: CallbackQuery):
    user = await get_user(call.from_user.id, call.from_user.username)
    new_status = 0 if user["is_active"] else 1
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("UPDATE users SET is_active = ? WHERE user_id = ?", (new_status, call.from_user.id))
        await db.commit()
    user["is_active"] = new_status
    await call.message.edit_text(format_menu_text(user), reply_markup=get_main_kb(user), parse_mode="HTML")
    await call.answer("Статус изменен")


@router.callback_query(F.data == "edit_text")
async def cb_edit_text(call: CallbackQuery, state: FSMContext):
    await state.set_state(BotStates.waiting_for_text)
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="❌ Отмена", callback_data="cancel_edit")]])
    await call.message.edit_text("✍️ Отправьте новый текст для автоответчика следующим сообщением:", reply_markup=kb)
    await call.answer()


@router.callback_query(F.data == "cancel_edit")
async def cb_cancel_edit(call: CallbackQuery, state: FSMContext):
    await state.clear()
    user = await get_user(call.from_user.id, call.from_user.username)
    await call.message.edit_text(format_menu_text(user), reply_markup=get_main_kb(user), parse_mode="HTML")
    await call.answer("Отменено")


@router.message(BotStates.waiting_for_text, F.text)
async def save_new_text(message: Message, state: FSMContext):
    new_text = message.text[:1000]
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "UPDATE users SET reply_text = ?, username = ? WHERE user_id = ?",
            (new_text, message.from_user.username, message.from_user.id),
        )
        await db.commit()
    await state.clear()
    user = await get_user(message.from_user.id, message.from_user.username)
    await message.answer(
        "✅ Текст автоответчика обновлен!\n\n" + format_menu_text(user),
        reply_markup=get_main_kb(user),
        parse_mode="HTML",
    )


# --- ОПЛАТА В TELEGRAM STARS ---
@router.callback_query(F.data == "buy_sub")
async def cb_buy_sub(call: CallbackQuery):
    await call.message.answer_invoice(
        title="Подписка на автоответчик (30 дней)",
        description="Автоматические ответы в личных сообщениях Telegram Business на 30 дней.",
        payload="sub_30_days",
        provider_token="",
        currency="XTR",
        prices=[LabeledPrice(label="30 дней подписки", amount=SUB_PRICE_STARS)],
    )
    await call.answer()


@router.pre_checkout_query()
async def on_pre_checkout(query: PreCheckoutQuery):
    await query.answer(ok=True)


@router.message(F.successful_payment)
async def on_successful_payment(message: Message):
    user = await get_user(message.from_user.id, message.from_user.username)
    now = datetime.now()
    current_until = datetime.fromisoformat(user["sub_until"]) if is_sub_active(user) else now
    new_until = (current_until + timedelta(days=30)).isoformat()

    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("UPDATE users SET sub_until = ? WHERE user_id = ?", (new_until, message.from_user.id))
        await db.commit()

    user["sub_until"] = new_until
    await message.answer(
        "🎉 Оплата прошла успешно! Подписка продлена на 30 дней.",
        reply_markup=get_main_kb(user),
    )


# --- TELEGRAM BUSINESS ЛОГИКА ---
@router.business_connection()
async def on_business_connection(connection: BusinessConnection):
    user_id = connection.user.id
    username = connection.user.username
    user = await get_user(user_id, username)
    conn_id = connection.id if connection.is_enabled else None

    async with aiosqlite.connect(DB_PATH) as db:
        if conn_id and not user["trial_used"]:
            trial_until = (datetime.now() + timedelta(days=TRIAL_DAYS)).isoformat()
            await db.execute(
                "UPDATE users SET connection_id = ?, username = ?, sub_until = ?, trial_used = 1 WHERE user_id = ?",
                (conn_id, username, trial_until, user_id),
            )
            try:
                await bot.send_message(
                    user_id,
                    f"🎁 Вы подключили бота к Telegram Business! Вам активирован бесплатный тестовый период на {TRIAL_DAYS} дн.",
                )
            except Exception:
                pass
        else:
            await db.execute(
                "UPDATE users SET connection_id = ?, username = ? WHERE user_id = ?",
                (conn_id, username, user_id),
            )
        await db.commit()


@router.business_message()
async def on_business_message(message: Message):
    if not message.from_user:
        return
    conn_id = message.business_connection_id
    if not conn_id:
        return

    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute("SELECT * FROM users WHERE connection_id = ?", (conn_id,)) as cursor:
            owner = await cursor.fetchone()

        if not owner:
            return
        owner = dict(owner)

        # Не отвечаем на собственные исходящие сообщения владельца
        if message.from_user.id == owner["user_id"]:
            return

        # Проверяем, включен ли бот и активна ли подписка
        if not owner["is_active"] or not is_sub_active(owner):
            return

    me = await bot.get_me()
    reply_kb = build_reply_kb(owner, me.username)
    await message.answer(owner["reply_text"], reply_markup=reply_kb)


# --- АДМИН-КОМАНДА ---
@router.message(Command("admin"))
async def cmd_admin(message: Message):
    if message.from_user.id != ADMIN_ID:
        return
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT COUNT(*) FROM users") as c1:
            total = (await c1.fetchone())[0]
        async with db.execute("SELECT COUNT(*) FROM users WHERE connection_id IS NOT NULL") as c2:
            connected = (await c2.fetchone())[0]
    await message.answer(
        f"📊 <b>Статистика бота:</b>\nВсего пользователей: {total}\nПодключили Business: {connected}",
        parse_mode="HTML",
    )


async def main():
    await init_db()
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
