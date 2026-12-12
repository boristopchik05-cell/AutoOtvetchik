import os
import asyncio
import logging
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
BOT_TOKEN = os.getenv("BOT_TOKEN", "8772336797:AAGmrZF6tEJ9CtSf2b8qK24uoqPiuCjx8S4")
ADMIN_ID = int(os.getenv("ADMIN_ID", "6323092696"))
SUB_PRICE_STARS = 100  # Цена подписки за 30 дней в Звездах
TRIAL_DAYS = 3  # Бесплатный пробный период (дней)
COOLDOWN_HOURS = 12  # Пауза перед повторным автоответом одному собеседнику (часов)
DB_PATH = "database.db"
# =============================================

logging.basicConfig(level=logging.INFO)
bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()
router = Router()
dp.include_router(router)


class EditTextState(StatesGroup):
    waiting_for_text = State()


# --- БАЗА ДАННЫХ ---
async def init_db():
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                connection_id TEXT,
                reply_text TEXT DEFAULT 'Здравствуйте! Сейчас я занят, отвечу вам как можно скорее.',
                is_active INTEGER DEFAULT 1,
                sub_until TEXT,
                trial_used INTEGER DEFAULT 0
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS cooldowns (
                owner_id INTEGER,
                chat_id INTEGER,
                last_reply TEXT,
                PRIMARY KEY (owner_id, chat_id)
            )
        """)
        await db.commit()


async def get_user(user_id: int):
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)) as cursor:
            row = await cursor.fetchone()
            if not row:
                await db.execute("INSERT INTO users (user_id) VALUES (?)", (user_id,))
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
        [InlineKeyboardButton(text=status_btn, callback_data="toggle_active")],
        [InlineKeyboardButton(text=f"⭐ Продлить подписку ({SUB_PRICE_STARS} Stars)", callback_data="buy_sub")],
        [InlineKeyboardButton(text="🔄 Обновить статус", callback_data="refresh_menu")],
    ])


def format_menu_text(user: dict) -> str:
    conn_status = "✅ Подключен" if user.get("connection_id") else "❌ Не подключен"
    if is_sub_active(user):
        until_dt = datetime.fromisoformat(user["sub_until"]).strftime("%d.%m.%Y %H:%M")
        sub_status = f"✅ Активна до <b>{until_dt}</b>"
    else:
        sub_status = "❌ Не активна (оплатите подписку или подключите бота для теста)"

    return (
        "🤖 <b>Панель управления автоответчиком</b>\n\n"
        f"🔗 <b>Telegram Business:</b> {conn_status}\n"
        f"💳 <b>Подписка:</b> {sub_status}\n"
        f"⏱ <b>Защита от спама:</b> 1 ответ раз в {COOLDOWN_HOURS} ч.\n\n"
        f"💬 <b>Ваш текущий текст:</b>\n<code>{user['reply_text']}</code>\n\n"
        "<i>Чтобы подключить бота: Настройки Telegram → Telegram Business → Чат-боты → выберите этого бота.</i>"
    )


# --- ЛИЧНЫЙ КАБИНЕТ ---
@router.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext):
    await state.clear()
    user = await get_user(message.from_user.id)
    await message.answer(format_menu_text(user), reply_markup=get_main_kb(user), parse_mode="HTML")


@router.callback_query(F.data == "refresh_menu")
async def cb_refresh(call: CallbackQuery):
    user = await get_user(call.from_user.id)
    try:
        await call.message.edit_text(format_menu_text(user), reply_markup=get_main_kb(user), parse_mode="HTML")
    except Exception:
        pass
    await call.answer("Обновлено")


@router.callback_query(F.data == "toggle_active")
async def cb_toggle(call: CallbackQuery):
    user = await get_user(call.from_user.id)
    new_status = 0 if user["is_active"] else 1
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("UPDATE users SET is_active = ? WHERE user_id = ?", (new_status, call.from_user.id))
        await db.commit()
    user["is_active"] = new_status
    await call.message.edit_text(format_menu_text(user), reply_markup=get_main_kb(user), parse_mode="HTML")
    await call.answer("Статус изменен")


@router.callback_query(F.data == "edit_text")
async def cb_edit_text(call: CallbackQuery, state: FSMContext):
    await state.set_state(EditTextState.waiting_for_text)
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="❌ Отмена", callback_data="cancel_edit")]])
    await call.message.edit_text("✍️ Отправьте новый текст для автоответчика следующим сообщением:", reply_markup=kb)
    await call.answer()


@router.callback_query(F.data == "cancel_edit")
async def cb_cancel_edit(call: CallbackQuery, state: FSMContext):
    await state.clear()
    user = await get_user(call.from_user.id)
    await call.message.edit_text(format_menu_text(user), reply_markup=get_main_kb(user), parse_mode="HTML")
    await call.answer("Отменено")


@router.message(EditTextState.waiting_for_text, F.text)
async def save_new_text(message: Message, state: FSMContext):
    new_text = message.text[:1000]
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("UPDATE users SET reply_text = ? WHERE user_id = ?", (new_text, message.from_user.id))
        await db.commit()
    await state.clear()
    user = await get_user(message.from_user.id)
    await message.answer("✅ Текст автоответчика обновлен!\n\n" + format_menu_text(user), reply_markup=get_main_kb(user), parse_mode="HTML")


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
    user = await get_user(message.from_user.id)
    now = datetime.now()
    current_until = datetime.fromisoformat(user["sub_until"]) if is_sub_active(user) else now
    new_until = (current_until + timedelta(days=30)).isoformat()

    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("UPDATE users SET sub_until = ? WHERE user_id = ?", (new_until, message.from_user.id))
        await db.commit()

    user["sub_until"] = new_until
    await message.answer("🎉 Оплата прошла успешно! Подписка продлена на 30 дней.", reply_markup=get_main_kb(user))


# --- TELEGRAM BUSINESS ЛОГИКА ---
@router.business_connection()
async def on_business_connection(connection: BusinessConnection):
    user_id = connection.user.id
    user = await get_user(user_id)
    conn_id = connection.id if connection.is_enabled else None

    async with aiosqlite.connect(DB_PATH) as db:
        if conn_id and not user["trial_used"]:
            trial_until = (datetime.now() + timedelta(days=TRIAL_DAYS)).isoformat()
            await db.execute(
                "UPDATE users SET connection_id = ?, sub_until = ?, trial_used = 1 WHERE user_id = ?",
                (conn_id, trial_until, user_id),
            )
            try:
                await bot.send_message(
                    user_id,
                    f"🎁 Вы подключили бота к Telegram Business! Вам активирован бесплатный тестовый период на {TRIAL_DAYS} дн.",
                )
            except Exception:
                pass
        else:
            await db.execute("UPDATE users SET connection_id = ? WHERE user_id = ?", (conn_id, user_id))
        await db.commit()


@router.business_message()
async def on_business_message(message: Message):
    conn_id = message.business_connection_id
    if not conn_id or not message.from_user:
        return

    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute("SELECT * FROM users WHERE connection_id = ?", (conn_id,)) as cursor:
            owner = await cursor.fetchone()

        if not owner:
            return
        owner = dict(owner)

        if message.from_user.id == owner["user_id"]:
            return

        if not owner["is_active"] or not is_sub_active(owner):
            return

        chat_id = message.chat.id
        now = datetime.now()
        async with db.execute(
            "SELECT last_reply FROM cooldowns WHERE owner_id = ? AND chat_id = ?",
            (owner["user_id"], chat_id),
        ) as c2:
            cd_row = await c2.fetchone()

        if cd_row:
            last_dt = datetime.fromisoformat(cd_row["last_reply"])
            if now - last_dt < timedelta(hours=COOLDOWN_HOURS):
                return

        await db.execute(
            "INSERT OR REPLACE INTO cooldowns (owner_id, chat_id, last_reply) VALUES (?, ?, ?)",
            (owner["user_id"], chat_id, now.isoformat()),
        )
        await db.commit()

    await message.answer(owner["reply_text"])


# --- АДМИН-КОМАНДА ---
@router.message(Command("admin"))
async def cmd_admin(message: Message):
    if ADMIN_ID == 0 or message.from_user.id != ADMIN_ID:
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
