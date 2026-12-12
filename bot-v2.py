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
SUB_PRICE_STARS = 25
TRIAL_DAYS = 3
MAX_TRIGGERS = 15
OFFLINE_TIMEOUT_MIN = 3  # Сколько минут после последнего сообщения владелец считается «не в сети»
DB_PATH = "database.db"
# =============================================

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()
router = Router()
dp.include_router(router)

class EditTextState(StatesGroup):
    waiting_for_text = State()

class AskQuestionState(StatesGroup):
    waiting_for_question = State()

class TriggerState(StatesGroup):
    waiting_for_keyword = State()
    waiting_for_response = State()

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
                btn_call INTEGER DEFAULT 1,
                btn_ask INTEGER DEFAULT 1,
                only_offline INTEGER DEFAULT 1,
                last_active TEXT
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS triggers (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER,
                keyword TEXT,
                response_text TEXT
            )
        """)
        for col_sql in [
            "ALTER TABLE users ADD COLUMN username TEXT",
            "ALTER TABLE users ADD COLUMN btn_call INTEGER DEFAULT 1",
            "ALTER TABLE users ADD COLUMN btn_ask INTEGER DEFAULT 1",
            "ALTER TABLE users ADD COLUMN only_offline INTEGER DEFAULT 1",
            "ALTER TABLE users ADD COLUMN last_active TEXT",
        ]:
            try:
                await db.execute(col_sql)
            except Exception:
                pass
        await db.commit()

async def get_user(user_id: int, username: str = None):
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        await db.execute(
            "INSERT OR IGNORE INTO users (user_id, username) VALUES (?, ?)",
            (user_id, username),
        )
        if username:
            await db.execute("UPDATE users SET username = ? WHERE user_id = ?", (username, user_id))
        await db.commit()
        async with db.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)) as cursor:
            row = await cursor.fetchone()
            return dict(row)

async def get_user_triggers(user_id: int) -> list:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT id, keyword, response_text FROM triggers WHERE user_id = ? ORDER BY id ASC",
            (user_id,),
        ) as cursor:
            rows = await cursor.fetchall()
            return [dict(r) for r in rows]

def is_sub_active(user: dict) -> bool:
    if not user.get("sub_until"):
        return False
    try:
        until = datetime.fromisoformat(user["sub_until"])
        return until > datetime.now()
    except ValueError:
        return False

def is_owner_online(user: dict) -> bool:
    last_act = user.get("last_active")
    if not last_act:
        return False
    try:
        last_dt = datetime.fromisoformat(last_act)
        return (datetime.now() - last_dt) < timedelta(minutes=OFFLINE_TIMEOUT_MIN)
    except ValueError:
        return False

# --- КЛАВИАТУРЫ ---
def get_main_kb(user: dict) -> InlineKeyboardMarkup:
    status_btn = "🟢 Автоответчик: ВКЛ" if user["is_active"] else "🔴 Автоответчик: ВЫКЛ"
    mode_btn = (
        f"🌙 Режим: Только когда не в сети ({OFFLINE_TIMEOUT_MIN} мин)"
        if user.get("only_offline", 1)
        else "⚡ Режим: Отвечать всегда"
    )
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✏️ Изменить основной текст", callback_data="edit_text")],
        [InlineKeyboardButton(text="🎯 Триггеры (ключевые слова)", callback_data="triggers_menu")],
        [InlineKeyboardButton(text="🔘 Функциональные кнопки", callback_data="func_buttons")],
        [InlineKeyboardButton(text=mode_btn, callback_data="toggle_offline_mode")],
        [InlineKeyboardButton(text=status_btn, callback_data="toggle_active")],
        [InlineKeyboardButton(text=f"⭐ Продлить подписку ({SUB_PRICE_STARS} Stars)", callback_data="buy_sub")],
        [InlineKeyboardButton(text="🔄 Обновить статус", callback_data="refresh_menu")],
    ])

def get_func_buttons_kb(user: dict) -> InlineKeyboardMarkup:
    call_status = "🟢 ВКЛ" if user.get("btn_call", 1) else "🔴 ВЫКЛ"
    ask_status = "🟢 ВКЛ" if user.get("btn_ask", 1) else "🔴 ВЫКЛ"
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=f"🚨 Экстренный вызов: {call_status}", callback_data="toggle_btn_call")],
        [InlineKeyboardButton(text=f"❓ Задать вопрос: {ask_status}", callback_data="toggle_btn_ask")],
        [InlineKeyboardButton(text="⬅️ Назад в меню", callback_data="back_to_main")],
    ])

def get_triggers_kb(triggers: list) -> InlineKeyboardMarkup:
    rows = []
    if len(triggers) < MAX_TRIGGERS:
        rows.append([InlineKeyboardButton(text="➕ Добавить триггер", callback_data="add_trigger")])
    for tr in triggers:
        kw_short = tr["keyword"][:25] + ("…" if len(tr["keyword"]) > 25 else "")
        rows.append([InlineKeyboardButton(text=f"🗑 Удалить: «{kw_short}»", callback_data=f"del_tr_{tr['id']}")])
    rows.append([InlineKeyboardButton(text="⬅️ Назад в меню", callback_data="back_to_main")])
    return InlineKeyboardMarkup(inline_keyboard=rows)

def format_triggers_text(triggers: list) -> str:
    lines = [
        f"🎯 <b>Триггеры по ключевым словам ({len(triggers)}/{MAX_TRIGGERS})</b>",
        "",
        "Если собеседник напишет слово из списка, бот отправит специальный ответ вместо обычного.",
        "",
    ]
    if not triggers:
        lines.append("<i>У вас пока нет ни одного триггера. Нажмите «Добавить триггер», чтобы создать первый.</i>")
    else:
        for i, tr in enumerate(triggers, 1):
            resp_short = tr["response_text"][:60] + ("…" if len(tr["response_text"]) > 60 else "")
            lines.append(f"{i}. <b>«{tr['keyword']}»</b> → <i>{resp_short}</i>")
    return "\n".join(lines)

def format_menu_text(user: dict, triggers_count: int = 0) -> str:
    conn_status = "✅ Подключен" if user.get("connection_id") else "❌ Не подключен"
    if is_sub_active(user):
        until_dt = datetime.fromisoformat(user["sub_until"]).strftime("%d.%m.%Y %H:%M")
        sub_status = f"✅ Активна до <b>{until_dt}</b>"
    else:
        sub_status = "❌ Не активна (оплатите подписку или подключите бота для теста)"

    call_txt = "ВКЛ" if user.get("btn_call", 1) else "ВЫКЛ"
    ask_txt = "ВКЛ" if user.get("btn_ask", 1) else "ВЫКЛ"
    mode_txt = (
        f"Только когда не в сети (пауза {OFFLINE_TIMEOUT_MIN} мин после ваших сообщений)"
        if user.get("only_offline", 1)
        else "Отвечать всегда (даже во время переписки)"
    )

    lines = [
        "🤖 <b>Панель управления автоответчиком</b>",
        "",
        f"🔗 <b>Telegram Business:</b> {conn_status}",
        f"💳 <b>Подписка:</b> {sub_status}",
        f"🌙 <b>Режим работы:</b> {mode_txt}",
        f"🎯 <b>Активных триггеров:</b> {triggers_count} из {MAX_TRIGGERS}",
        f"🔘 <b>Кнопки под ответом:</b> Вызов ({call_txt}) | Вопрос ({ask_txt})",
        "",
        "💬 <b>Основной текст автоответчика:</b>",
        f"<code>{user['reply_text']}</code>",
        "",
        "<i>Подключение: Настройки Telegram → Telegram Business → Чат-боты → выберите этого бота.</i>",
    ]
    return "\n".join(lines)

# --- СТАРТ И ОБРАБОТКА ПЕРЕХОДОВ С КНОПОК СОБЕСЕДНИКА ---
@router.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext):
    await state.clear()
    args = message.text.split(maxsplit=1)
    payload = args[1] if len(args) > 1 else ""

    if payload.startswith("call_"):
        try:
            owner_id = int(payload.replace("call_", ""))
        except ValueError:
            await message.answer("Ошибка ссылки вызова.")
            return

        owner = await get_user(owner_id)
        owner_tag = f"@{owner['username']}" if owner.get("username") else f"пользователя (ID: {owner_id})"
        status_msg = await message.answer(f"⏳ Вызываем {owner_tag}...")

        caller_name = message.from_user.full_name
        caller_user = f" (@{message.from_user.username})" if message.from_user.username else ""
        try:
            await bot.send_message(
                owner_id,
                f"🚨 <b>СРОЧНЫЙ ВЫЗОВ!</b>\nВас экстренно вызывает <b>{caller_name}</b>{caller_user}!",
                parse_mode="HTML",
            )
            await status_msg.edit_text(f"✅ {owner_tag} успешно вызван! Уведомление доставлено.")
        except Exception as e:
            logger.error(f"Ошибка отправки экстренного вызова: {e}")
            await status_msg.edit_text("❌ Не удалось доставить вызов пользователю (возможно, он заблокировал бота).")
        return

    if payload.startswith("ask_"):
        try:
            owner_id = int(payload.replace("ask_", ""))
        except ValueError:
            await message.answer("Ошибка ссылки вопроса.")
            return

        owner = await get_user(owner_id)
        owner_tag = f"@{owner['username']}" if owner.get("username") else "пользователю"
        await state.set_state(AskQuestionState.waiting_for_question)
        await state.update_data(target_owner_id=owner_id)
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="❌ Отмена", callback_data="cancel_ask")]
        ])
        await message.answer(
            f"❓ Напишите ваш вопрос для <b>{owner_tag}</b> следующим сообщением — я сразу передам его:",
            reply_markup=kb,
            parse_mode="HTML",
        )
        return

    user = await get_user(message.from_user.id, message.from_user.username)
    triggers = await get_user_triggers(message.from_user.id)
    await message.answer(format_menu_text(user, len(triggers)), reply_markup=get_main_kb(user), parse_mode="HTML")

@router.callback_query(F.data == "cancel_ask")
async def cb_cancel_ask(call: CallbackQuery, state: FSMContext):
    await state.clear()
    await call.message.edit_text("❌ Отправка вопроса отменена.")
    await call.answer()

@router.message(AskQuestionState.waiting_for_question, F.text)
async def process_visitor_question(message: Message, state: FSMContext):
    data = await state.get_data()
    owner_id = data.get("target_owner_id")
    await state.clear()

    if not owner_id:
        await message.answer("Произошла ошибка. Попробуйте нажать кнопку «Задать вопрос» еще раз.")
        return

    sender_name = message.from_user.full_name
    sender_user = f" (@{message.from_user.username})" if message.from_user.username else ""
    try:
        await bot.send_message(
            owner_id,
            f"📩 <b>Новый вопрос через автоответчик!</b>\n"
            f"👤 <b>От:</b> {sender_name}{sender_user}\n\n"
            f"💬 <b>Вопрос:</b>\n{message.text}",
            parse_mode="HTML",
        )
        await message.answer("✅ Ваш вопрос успешно отправлен! Ожидайте ответа в личных сообщениях.")
    except Exception as e:
        logger.error(f"Ошибка отправки вопроса: {e}")
        await message.answer("❌ Не удалось отправить вопрос пользователю.")

# --- УПРАВЛЕНИЕ ТРИГГЕРАМИ ---
@router.callback_query(F.data == "triggers_menu")
async def cb_triggers_menu(call: CallbackQuery, state: FSMContext):
    await state.clear()
    triggers = await get_user_triggers(call.from_user.id)
    await call.message.edit_text(
        format_triggers_text(triggers),
        reply_markup=get_triggers_kb(triggers),
        parse_mode="HTML",
    )
    await call.answer()

@router.callback_query(F.data == "add_trigger")
async def cb_add_trigger(call: CallbackQuery, state: FSMContext):
    triggers = await get_user_triggers(call.from_user.id)
    if len(triggers) >= MAX_TRIGGERS:
        await call.answer(f"Достигнут лимит в {MAX_TRIGGERS} триггеров!", show_alert=True)
        return
    await state.set_state(TriggerState.waiting_for_keyword)
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="❌ Отмена", callback_data="triggers_menu")]
    ])
    await call.message.edit_text(
        "🔑 <b>Шаг 1 из 2.</b>\nВведите ключевое слово или фразу, на которую должен реагировать бот (например: <code>прайс</code>, <code>карта</code> или <code>адрес</code>):",
        reply_markup=kb,
        parse_mode="HTML",
    )
    await call.answer()

@router.message(TriggerState.waiting_for_keyword, F.text)
async def process_trigger_keyword(message: Message, state: FSMContext):
    keyword = message.text.strip().lower()[:100]
    if not keyword:
        await message.answer("Введите непустое ключевое слово:")
        return
    await state.update_data(trigger_keyword=keyword)
    await state.set_state(TriggerState.waiting_for_response)
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="❌ Отмена", callback_data="triggers_menu")]
    ])
    await message.answer(
        f"💬 <b>Шаг 2 из 2.</b>\nТеперь отправьте текст, которым бот ответит на слово <b>«{keyword}»</b>:",
        reply_markup=kb,
        parse_mode="HTML",
    )

@router.message(TriggerState.waiting_for_response, F.text)
async def process_trigger_response(message: Message, state: FSMContext):
    data = await state.get_data()
    keyword = data.get("trigger_keyword")
    response_text = message.text.strip()[:1000]
    await state.clear()

    if not keyword or not response_text:
        await message.answer("Ошибка сохранения триггера. Попробуйте снова.")
        return

    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT INTO triggers (user_id, keyword, response_text) VALUES (?, ?, ?)",
            (message.from_user.id, keyword, response_text),
        )
        await db.commit()

    triggers = await get_user_triggers(message.from_user.id)
    await message.answer(
        f"✅ Триггер <b>«{keyword}»</b> добавлен!\n\n" + format_triggers_text(triggers),
        reply_markup=get_triggers_kb(triggers),
        parse_mode="HTML",
    )

@router.callback_query(F.data.startswith("del_tr_"))
async def cb_delete_trigger(call: CallbackQuery):
    try:
        tr_id = int(call.data.replace("del_tr_", ""))
    except ValueError:
        await call.answer("Ошибка удаления")
        return

    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("DELETE FROM triggers WHERE id = ? AND user_id = ?", (tr_id, call.from_user.id))
        await db.commit()

    triggers = await get_user_triggers(call.from_user.id)
    await call.message.edit_text(
        format_triggers_text(triggers),
        reply_markup=get_triggers_kb(triggers),
        parse_mode="HTML",
    )
    await call.answer("Триггер удален")

# --- УПРАВЛЕНИЕ ЛИЧНЫМ КАБИНЕТОМ ---
@router.callback_query(F.data == "refresh_menu")
async def cb_refresh(call: CallbackQuery):
    user = await get_user(call.from_user.id, call.from_user.username)
    triggers = await get_user_triggers(call.from_user.id)
    try:
        await call.message.edit_text(format_menu_text(user, len(triggers)), reply_markup=get_main_kb(user), parse_mode="HTML")
    except Exception:
        pass
    await call.answer("Обновлено")

@router.callback_query(F.data == "back_to_main")
async def cb_back_to_main(call: CallbackQuery, state: FSMContext):
    await state.clear()
    user = await get_user(call.from_user.id, call.from_user.username)
    triggers = await get_user_triggers(call.from_user.id)
    await call.message.edit_text(format_menu_text(user, len(triggers)), reply_markup=get_main_kb(user), parse_mode="HTML")
    await call.answer()

@router.callback_query(F.data == "toggle_offline_mode")
async def cb_toggle_offline_mode(call: CallbackQuery):
    user = await get_user(call.from_user.id, call.from_user.username)
    triggers = await get_user_triggers(call.from_user.id)
    new_mode = 0 if user.get("only_offline", 1) else 1
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("UPDATE users SET only_offline = ? WHERE user_id = ?", (new_mode, call.from_user.id))
        await db.commit()
    user["only_offline"] = new_mode
    await call.message.edit_text(format_menu_text(user, len(triggers)), reply_markup=get_main_kb(user), parse_mode="HTML")
    msg = (
        f"Режим изменен: бот отвечает, только если вы не писали {OFFLINE_TIMEOUT_MIN} мин."
        if new_mode
        else "Режим изменен: бот отвечает всегда."
    )
    await call.answer(msg)

@router.callback_query(F.data == "func_buttons")
async def cb_func_buttons(call: CallbackQuery):
    user = await get_user(call.from_user.id, call.from_user.username)
    text = (
        "🔘 <b>Настройка функциональных кнопок</b>\n\n"
        "Выберите, какие кнопки будут прикрепляться под текстом вашего автоответчика:\n\n"
        "• <b>🚨 Экстренный вызов</b> — собеседник нажимает кнопку, и бот присылает вам срочное уведомление о вызове.\n"
        "• <b>❓ Задать вопрос</b> — собеседник пишет свой вопрос в боте, и он сразу пересылается вам."
    )
    await call.message.edit_text(text, reply_markup=get_func_buttons_kb(user), parse_mode="HTML")
    await call.answer()

@router.callback_query(F.data == "toggle_btn_call")
async def cb_toggle_btn_call(call: CallbackQuery):
    user = await get_user(call.from_user.id)
    new_val = 0 if user.get("btn_call", 1) else 1
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("UPDATE users SET btn_call = ? WHERE user_id = ?", (new_val, call.from_user.id))
        await db.commit()
    user["btn_call"] = new_val
    await call.message.edit_reply_markup(reply_markup=get_func_buttons_kb(user))
    await call.answer("Настройка кнопки вызова изменена")

@router.callback_query(F.data == "toggle_btn_ask")
async def cb_toggle_btn_ask(call: CallbackQuery):
    user = await get_user(call.from_user.id)
    new_val = 0 if user.get("btn_ask", 1) else 1
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("UPDATE users SET btn_ask = ? WHERE user_id = ?", (new_val, call.from_user.id))
        await db.commit()
    user["btn_ask"] = new_val
    await call.message.edit_reply_markup(reply_markup=get_func_buttons_kb(user))
    await call.answer("Настройка кнопки вопроса изменена")

@router.callback_query(F.data == "toggle_active")
async def cb_toggle(call: CallbackQuery):
    user = await get_user(call.from_user.id, call.from_user.username)
    triggers = await get_user_triggers(call.from_user.id)
    new_status = 0 if user["is_active"] else 1
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("UPDATE users SET is_active = ? WHERE user_id = ?", (new_status, call.from_user.id))
        await db.commit()
    user["is_active"] = new_status
    await call.message.edit_text(format_menu_text(user, len(triggers)), reply_markup=get_main_kb(user), parse_mode="HTML")
    await call.answer("Статус изменен")

@router.callback_query(F.data == "edit_text")
async def cb_edit_text(call: CallbackQuery, state: FSMContext):
    await state.set_state(EditTextState.waiting_for_text)
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="❌ Отмена", callback_data="cancel_edit")]])
    await call.message.edit_text("✍️ Отправьте новый основной текст для автоответчика следующим сообщением:", reply_markup=kb)
    await call.answer()

@router.callback_query(F.data == "cancel_edit")
async def cb_cancel_edit(call: CallbackQuery, state: FSMContext):
    await state.clear()
    user = await get_user(call.from_user.id, call.from_user.username)
    triggers = await get_user_triggers(call.from_user.id)
    await call.message.edit_text(format_menu_text(user, len(triggers)), reply_markup=get_main_kb(user), parse_mode="HTML")
    await call.answer("Отменено")

@router.message(EditTextState.waiting_for_text, F.text)
async def save_new_text(message: Message, state: FSMContext):
    new_text = message.text[:1000]
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("UPDATE users SET reply_text = ? WHERE user_id = ?", (new_text, message.from_user.id))
        await db.commit()
    await state.clear()
    user = await get_user(message.from_user.id, message.from_user.username)
    triggers = await get_user_triggers(message.from_user.id)
    await message.answer("✅ Основной текст обновлен!\n\n" + format_menu_text(user, len(triggers)), reply_markup=get_main_kb(user), parse_mode="HTML")

# --- ОПЛАТА В TELEGRAM STARS ---
@router.callback_query(F.data == "buy_sub")
async def cb_buy_sub(call: CallbackQuery):
    await call.message.answer_invoice(
        title="Подписка на автоответчик (30 дней)",
        description="Автоматические ответы и триггеры в Telegram Business на 30 дней.",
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
    await message.answer("🎉 Оплата прошла успешно! Подписка продлена на 30 дней.", reply_markup=get_main_kb(user))

# --- TELEGRAM BUSINESS ЛОГИКА ---
@router.business_connection()
async def on_business_connection(connection: BusinessConnection):
    user_id = connection.user.id
    username = connection.user.username
    logger.info(f"[BUSINESS_CONNECTION] user_id={user_id}, enabled={connection.is_enabled}, conn_id={connection.id}")
    user = await get_user(user_id, username)
    conn_id = connection.id if connection.is_enabled else None

    async with aiosqlite.connect(DB_PATH) as db:
        if conn_id and not user["trial_used"]:
            trial_until = (datetime.now() + timedelta(days=TRIAL_DAYS)).isoformat()
            await db.execute(
                "UPDATE users SET connection_id = ?, sub_until = ?, trial_used = 1, username = ? WHERE user_id = ?",
                (conn_id, trial_until, username, user_id),
            )
            try:
                await bot.send_message(
                    user_id,
                    f"🎁 Вы подключили бота к Telegram Business! Вам активирован бесплатный тестовый период на {TRIAL_DAYS} дн.",
                )
            except Exception as e:
                logger.error(f"Не удалось отправить уведомление о триале: {e}")
        else:
            await db.execute(
                "UPDATE users SET connection_id = ?, username = ? WHERE user_id = ?",
                (conn_id, username, user_id),
            )
        await db.commit()

@router.business_message()
async def on_business_message(message: Message):
    conn_id = message.business_connection_id
    sender_id = message.from_user.id if message.from_user else None

    if not conn_id or not sender_id:
        return

    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute("SELECT * FROM users WHERE connection_id = ?", (conn_id,)) as cursor:
            owner = await cursor.fetchone()

    if not owner:
        return

    owner = dict(owner)

    # Если сообщение отправил сам владелец аккаунта — фиксируем его активность «в сети»
    if sender_id == owner["user_id"]:
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute(
                "UPDATE users SET last_active = ? WHERE user_id = ?",
                (datetime.now().isoformat(), owner["user_id"]),
            )
            await db.commit()
        logger.info(f"[BUSINESS_MSG] Владелец {owner['user_id']} в сети (отправил сообщение), таймер обновлен.")
        return

    if not owner["is_active"] or not is_sub_active(owner):
        return

    # Проверка режима «Отвечать только когда не в сети»
    if owner.get("only_offline", 1) and is_owner_online(owner):
        logger.info(f"[BUSINESS_MSG] Пропуск: владелец {owner['user_id']} недавно был в сети (< {OFFLINE_TIMEOUT_MIN} мин).")
        return

    # Проверяем триггеры по ключевым словам
    reply_text = owner["reply_text"]
    incoming_text = (message.text or message.caption or "").lower()
    if incoming_text:
        triggers = await get_user_triggers(owner["user_id"])
        for tr in triggers:
            if tr["keyword"] in incoming_text:
                reply_text = tr["response_text"]
                logger.info(f"[BUSINESS_MSG] Сработал триггер «{tr['keyword']}»")
                break

    me = await bot.get_me()
    bot_username = me.username
    buttons = []
    if owner.get("btn_call", 1):
        buttons.append([
            InlineKeyboardButton(
                text="🚨 Экстренный вызов",
                url=f"https://t.me/{bot_username}?start=call_{owner['user_id']}",
            )
        ])
    if owner.get("btn_ask", 1):
        buttons.append([
            InlineKeyboardButton(
                text="❓ Задать вопрос",
                url=f"https://t.me/{bot_username}?start=ask_{owner['user_id']}",
            )
        ])

    reply_markup = InlineKeyboardMarkup(inline_keyboard=buttons) if buttons else None

    try:
        await bot.send_message(
            chat_id=message.chat.id,
            text=reply_text,
            reply_markup=reply_markup,
            business_connection_id=conn_id,
        )
        logger.info(f"[BUSINESS_MSG] Успешно отправлен автоответ в chat_id={message.chat.id}")
    except Exception as e:
        logger.error(f"[BUSINESS_MSG] Ошибка отправки сообщения: {e}")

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
        async with db.execute("SELECT COUNT(*) FROM triggers") as c3:
            total_tr = (await c3.fetchone())[0]
    await message.answer(
        f"📊 <b>Статистика бота:</b>\n"
        f"Всего пользователей: {total}\n"
        f"Подключили Business: {connected}\n"
        f"Создано триггеров: {total_tr}",
        parse_mode="HTML",
    )

async def main():
    await init_db()
    await dp.start_polling(
        bot,
        allowed_updates=["message", "callback_query", "pre_checkout_query", "business_connection", "business_message"],
    )

if __name__ == "__main__":
    asyncio.run(main())
