"""Boxgram bot: shop, transactional wallet and authenticated OTP delivery.

The bot deliberately does not provision phone numbers. Admins can assign only
real numbers that they control and have provisioned through a legitimate provider.
"""
import asyncio
import hashlib
import hmac
import html
import json
import os
import re
import sqlite3
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from aiohttp import web
from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command
from aiogram.types import Message, KeyboardButton, ReplyKeyboardMarkup, LabeledPrice

TOKEN = os.environ["BOT_TOKEN"].strip()
if not TOKEN or ":" not in TOKEN:
    raise RuntimeError("BOT_TOKEN is missing or malformed")
ADMINS = {int(x) for x in os.getenv("ADMIN_IDS", "").split(",") if x.strip().isdigit()}
DB = os.getenv("DATABASE_PATH", "/opt/boxgram-bot/data.sqlite3")
OTP_SECRET = os.getenv("TELESRV_OTP_WEBHOOK_SECRET", "").strip()
bot = Bot(TOKEN)
dp = Dispatcher()


def now():
    return datetime.now(timezone.utc).isoformat()


def normalize_phone(value):
    """Normalize a human-formatted phone number without silently eating text."""
    if not isinstance(value, str):
        return ""
    value = value.strip()
    if not value or not re.fullmatch(r"\+?[0-9\s().-]+", value):
        return ""
    if "+" in value and not value.startswith("+"):
        return ""
    digits = re.sub(r"\D", "", value)
    return "+" + digits if digits else ""


def valid_e164(value):
    return bool(re.fullmatch(r"\+[1-9][0-9]{7,14}", value))


def connect():
    db = sqlite3.connect(DB, timeout=20)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    db.execute("PRAGMA busy_timeout=20000")
    return db


def init_db():
    Path(DB).parent.mkdir(parents=True, exist_ok=True)
    with connect() as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.executescript("""
        CREATE TABLE IF NOT EXISTS users(
            tg_id INTEGER PRIMARY KEY, username TEXT, phone TEXT UNIQUE,
            assigned_number TEXT, balance INTEGER NOT NULL DEFAULT 0,
            created TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS items(
            id INTEGER PRIMARY KEY, category TEXT NOT NULL, title TEXT NOT NULL,
            price INTEGER NOT NULL CHECK(price >= 0), stock INTEGER NOT NULL CHECK(stock >= 0),
            delivery TEXT NOT NULL DEFAULT '', active INTEGER NOT NULL DEFAULT 1
        );
        CREATE TABLE IF NOT EXISTS purchases(
            id INTEGER PRIMARY KEY, tg_id INTEGER NOT NULL, item_id INTEGER,
            title TEXT NOT NULL, price INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'paid',
            created TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS wallet_ledger(
            id INTEGER PRIMARY KEY, tg_id INTEGER NOT NULL, delta INTEGER NOT NULL,
            reason TEXT NOT NULL, actor_id INTEGER, created TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS deliveries(
            id TEXT PRIMARY KEY, created INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS payment_intents(
            payload TEXT PRIMARY KEY, tg_id INTEGER NOT NULL, amount INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending', created TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS star_payments(
            charge_id TEXT PRIMARY KEY, payload TEXT NOT NULL UNIQUE,
            tg_id INTEGER NOT NULL, amount INTEGER NOT NULL, created TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS payment_exceptions(
            id INTEGER PRIMARY KEY, event_key TEXT NOT NULL UNIQUE,
            charge_id TEXT, payload TEXT NOT NULL, tg_id INTEGER NOT NULL,
            amount INTEGER NOT NULL, currency TEXT NOT NULL, reason TEXT NOT NULL,
            created TEXT NOT NULL, resolved_at TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_payment_exceptions_open
            ON payment_exceptions(resolved_at,id DESC);
        CREATE TABLE IF NOT EXISTS item_stock_units(
            id INTEGER PRIMARY KEY, item_id INTEGER NOT NULL, secret TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'available', purchase_id INTEGER UNIQUE,
            created TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_stock_units_available ON item_stock_units(item_id,status,id);
        CREATE INDEX IF NOT EXISTS idx_purchases_user ON purchases(tg_id, id DESC);
        CREATE INDEX IF NOT EXISTS idx_ledger_user ON wallet_ledger(tg_id, id DESC);
        """)
        purchase_columns = {row['name'] for row in db.execute('PRAGMA table_info(purchases)')}
        if 'unit_id' not in purchase_columns:
            db.execute('ALTER TABLE purchases ADD COLUMN unit_id INTEGER')
        # Backfill ledger once for databases created by the previous bot version.
        db.execute("""
            INSERT INTO wallet_ledger(tg_id,delta,reason,actor_id,created)
            SELECT u.tg_id,u.balance,'legacy balance migration',NULL,?
            FROM users u
            WHERE u.balance != 0
              AND NOT EXISTS (SELECT 1 FROM wallet_ledger l WHERE l.tg_id=u.tg_id)
        """, (now(),))


def refund_purchase(purchase_id, actor_id):
    """Refund one paid order exactly once; restore stock and wallet atomically."""
    with connect() as db:
        db.execute("BEGIN IMMEDIATE")
        purchase = db.execute(
            "SELECT id,tg_id,item_id,title,price,status,unit_id FROM purchases WHERE id=?",
            (purchase_id,),
        ).fetchone()
        if not purchase:
            db.rollback()
            return "not_found"
        if purchase["status"] == "refunded":
            db.rollback()
            return "already_refunded"
        if purchase["status"] != "paid":
            db.rollback()
            return "not_refundable"
        user_update = db.execute(
            "UPDATE users SET balance=balance+? WHERE tg_id=?",
            (purchase["price"], purchase["tg_id"]),
        )
        if user_update.rowcount != 1:
            db.rollback()
            return "user_missing"
        db.execute("UPDATE purchases SET status='refunded' WHERE id=? AND status='paid'",
                   (purchase_id,))
        if purchase["item_id"] is not None:
            if purchase["unit_id"] is not None:
                # A delivered secret may already be visible to the buyer; never resell it.
                db.execute(
                    "UPDATE item_stock_units SET status='refunded' WHERE id=? AND purchase_id=?",
                    (purchase["unit_id"], purchase_id),
                )
            else:
                db.execute("UPDATE items SET stock=stock+1 WHERE id=?", (purchase["item_id"],))
        db.execute(
            "INSERT INTO wallet_ledger(tg_id,delta,reason,actor_id,created) VALUES(?,?,?,?,?)",
            (purchase["tg_id"], purchase["price"],
             f"refund purchase #{purchase_id}: {purchase['title']}", actor_id, now()),
        )
        db.commit()
        return "refunded"


def record_payment_exception(payment, tg_id, reason):
    """Persist an unmatched/duplicate successful payment for manual reconciliation."""
    charge_id = str(payment.telegram_payment_charge_id or "")
    payload = str(payment.invoice_payload or "")
    event_key = hashlib.sha256(
        f"{charge_id}|{payload}|{tg_id}|{payment.total_amount}|{reason}".encode()
    ).hexdigest()
    with connect() as db:
        db.execute(
            """INSERT OR IGNORE INTO payment_exceptions
               (event_key,charge_id,payload,tg_id,amount,currency,reason,created)
               VALUES(?,?,?,?,?,?,?,?)""",
            (event_key, charge_id, payload, tg_id, int(payment.total_amount),
             str(payment.currency), reason, now()),
        )


def is_admin(message):
    return bool(message.from_user and message.from_user.id in ADMINS)


def register(message):
    with connect() as db:
        db.execute(
            """INSERT INTO users(tg_id,username,created) VALUES(?,?,?)
               ON CONFLICT(tg_id) DO UPDATE SET username=excluded.username""",
            (message.from_user.id, message.from_user.username or "", now()),
        )


def keyboard():
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="📱 Привязать номер", request_contact=True)],
            [KeyboardButton(text="🛍 Магазин"), KeyboardButton(text="💰 Баланс")],
            [KeyboardButton(text="☎️ Мой номер"), KeyboardButton(text="🧾 Покупки")],
        ],
        resize_keyboard=True,
    )


@dp.message(Command("start"))
async def start(message: Message):
    register(message)
    await message.answer(
        "Boxgram. Привяжи свой Telegram-контакт. Покупки и баланс доступны в меню.",
        reply_markup=keyboard(),
    )


@dp.message(F.contact)
async def contact(message: Message):
    if not message.contact or message.contact.user_id != message.from_user.id:
        await message.answer("Отправь именно свой контакт кнопкой.")
        return
    phone = normalize_phone(message.contact.phone_number)
    if not valid_e164(phone):
        await message.answer("Telegram передал номер в неподдерживаемом формате. Проверь номер в настройках аккаунта.")
        return
    try:
        with connect() as db:
            cur = db.execute("UPDATE users SET phone=? WHERE tg_id=?",
                             (phone, message.from_user.id))
        if cur.rowcount != 1:
            await message.answer("Сначала нажми /start.")
            return
        await message.answer("Контакт привязан.")
    except sqlite3.IntegrityError:
        await message.answer("Этот номер уже привязан к другому аккаунту.")


@dp.message(Command("topup"))
async def topup(message: Message):
    parts = (message.text or "").split()
    if len(parts) != 2 or not parts[1].isdigit():
        await message.answer("Формат: /topup КОЛИЧЕСТВО_STARS (от 1 до 100000)")
        return
    amount = int(parts[1])
    if not 1 <= amount <= 100000:
        await message.answer("Можно купить от 1 до 100000 ⭐ за один платёж.")
        return
    with connect() as db:
        user = db.execute("SELECT tg_id FROM users WHERE tg_id=?", (message.from_user.id,)).fetchone()
        if not user:
            await message.answer("Сначала нажми /start.")
            return
        payload = uuid.uuid4().hex
        db.execute("INSERT INTO payment_intents(payload,tg_id,amount,status,created) VALUES(?,?,?,'pending',?)", (payload, message.from_user.id, amount, now()))
    try:
        await bot.send_invoice(chat_id=message.chat.id, title="Пополнение баланса Boxgram", description=f"Зачисление {amount} ⭐ на внутренний баланс Boxgram", payload=payload, provider_token="", currency="XTR", prices=[LabeledPrice(label="Stars", amount=amount)])
    except Exception:
        with connect() as db:
            db.execute("DELETE FROM payment_intents WHERE payload=? AND status='pending'", (payload,))
        raise

@dp.pre_checkout_query()
async def pre_checkout(query):
    with connect() as db:
        intent = db.execute("SELECT tg_id,amount,status FROM payment_intents WHERE payload=?", (query.invoice_payload,)).fetchone()
    valid = bool(intent and intent["tg_id"] == query.from_user.id and intent["amount"] == query.total_amount and query.currency == "XTR" and intent["status"] == "pending")
    await query.answer(ok=valid, error_message=None if valid else "Счёт недействителен или уже использован.")

@dp.message(F.successful_payment)
async def successful_payment(message: Message):
    payment = message.successful_payment
    if not payment or payment.currency != "XTR":
        await message.answer("Платёж отклонён: неподдерживаемая валюта.")
        return
    with connect() as db:
        db.execute("BEGIN IMMEDIATE")
        intent = db.execute("SELECT tg_id,amount,status FROM payment_intents WHERE payload=?", (payment.invoice_payload,)).fetchone()
        if not intent or intent["tg_id"] != message.from_user.id or intent["amount"] != payment.total_amount:
            db.rollback()
            record_payment_exception(payment, message.from_user.id, "invoice_mismatch")
            await message.answer("Платёж получен, но данные счёта не совпали. Событие сохранено для проверки администратором.")
            return
        if intent["status"] == "paid":
            db.rollback()
            record_payment_exception(payment, message.from_user.id, "intent_already_paid")
            await message.answer("Этот счёт уже отмечен как оплаченный. Событие сохранено для проверки.")
            return
        try:
            db.execute("INSERT INTO star_payments(charge_id,payload,tg_id,amount,created) VALUES(?,?,?,?,?)", (payment.telegram_payment_charge_id, payment.invoice_payload, message.from_user.id, payment.total_amount, now()))
        except sqlite3.IntegrityError:
            db.rollback()
            record_payment_exception(payment, message.from_user.id, "duplicate_charge_or_payload")
            await message.answer("Этот платёж уже зарегистрирован. Повторное зачисление заблокировано; событие сохранено для проверки.")
            return
        updated = db.execute("UPDATE users SET balance=balance+? WHERE tg_id=?", (payment.total_amount, message.from_user.id))
        if updated.rowcount != 1:
            db.rollback()
            await message.answer("Не удалось зачислить платёж. Обратись в поддержку.")
            return
        db.execute("UPDATE payment_intents SET status='paid' WHERE payload=?", (payment.invoice_payload,))
        db.execute("INSERT INTO wallet_ledger(tg_id,delta,reason,actor_id,created) VALUES(?,?,?,?,?)", (message.from_user.id, payment.total_amount, "Telegram Stars top-up", message.from_user.id, now()))
        db.commit()
    await message.answer(f"Зачислено {payment.total_amount} ⭐. Новый баланс обновлён.")


@dp.message(F.text == "💰 Баланс")
async def balance(message: Message):
    with connect() as db:
        user = db.execute("SELECT balance FROM users WHERE tg_id=?",
                           (message.from_user.id,)).fetchone()
    await message.answer(f"Баланс: {user['balance'] if user else 0} ⭐")


@dp.message(F.text == "☎️ Мой номер")
async def my_number(message: Message):
    with connect() as db:
        user = db.execute("SELECT phone,assigned_number FROM users WHERE tg_id=?",
                          (message.from_user.id,)).fetchone()
    if not user:
        await message.answer("Нажми /start.")
        return
    await message.answer(
        f"Контакт: {user['phone'] or 'не привязан'}\n"
        f"Номер Boxgram: {user['assigned_number'] or 'не назначен'}"
    )


@dp.message(F.text == "🛍 Магазин")
@dp.message(Command("shop"))
async def shop(message: Message):
    with connect() as db:
        items = db.execute(
            "SELECT id,category,title,price,stock FROM items WHERE active=1 ORDER BY id"
        ).fetchall()
    if not items:
        await message.answer("Каталог пока пуст.")
        return
    await message.answer("\n".join(
        f"#{x['id']} · {x['category']} · {x['title']} — {x['price']} ⭐ (остаток {x['stock']})"
        for x in items
    ) + "\nПокупка: /buy ID")


@dp.message(Command("buy"))
async def buy(message: Message):
    args = (message.text or "").split()
    if len(args) != 2 or not args[1].isdigit():
        await message.answer("Формат: /buy ID")
        return
    item_id = int(args[1])
    with connect() as db:
        db.execute("BEGIN IMMEDIATE")
        user = db.execute("SELECT balance FROM users WHERE tg_id=?", (message.from_user.id,)).fetchone()
        item = db.execute("SELECT * FROM items WHERE id=? AND active=1", (item_id,)).fetchone()
        if not item or item["stock"] < 1:
            db.rollback()
            await message.answer("Товар недоступен.")
            return
        if not user or user["balance"] < item["price"]:
            db.rollback()
            await message.answer("Недостаточно средств.")
            return
        unit = db.execute("SELECT id,secret FROM item_stock_units WHERE item_id=? AND status='available' ORDER BY id LIMIT 1", (item_id,)).fetchone()
        db.execute("UPDATE users SET balance=balance-? WHERE tg_id=?", (item["price"], message.from_user.id))
        stock_update = db.execute("UPDATE items SET stock=stock-1 WHERE id=? AND stock>0", (item_id,))
        if stock_update.rowcount != 1:
            db.rollback()
            await message.answer("Товар только что закончился. Обнови каталог.")
            return
        cur = db.execute("INSERT INTO purchases(tg_id,item_id,title,price,status,created,unit_id) VALUES(?,?,?,?,?,?,?)", (message.from_user.id, item_id, item["title"], item["price"], "paid", now(), unit["id"] if unit else None))
        if unit:
            db.execute("UPDATE item_stock_units SET status='sold',purchase_id=? WHERE id=? AND status='available'", (cur.lastrowid, unit["id"]))
        db.execute("INSERT INTO wallet_ledger(tg_id,delta,reason,actor_id,created) VALUES(?,?,?,?,?)", (message.from_user.id, -item["price"], f"purchase #{cur.lastrowid}: {item['title']}", message.from_user.id, now()))
        db.commit()
    delivery = unit["secret"] if unit else (item["delivery"] or "Ожидай выдачи администратором.")
    await message.answer(f"Заказ #{cur.lastrowid} оформлен.\n{html.escape(delivery)}")




@dp.message(F.text == "🧾 Покупки")
@dp.message(Command("history"))
async def history(message: Message):
    with connect() as db:
        rows = db.execute(
            "SELECT id,title,price,status,created FROM purchases WHERE tg_id=? ORDER BY id DESC LIMIT 20",
            (message.from_user.id,),
        ).fetchall()
    await message.answer("\n".join(
        f"#{x['id']} {x['title']} — {x['price']} ⭐ · {x['status']} · {x['created'][:10]}"
        for x in rows
    ) or "Покупок нет.")


@dp.message(Command("additem"))
async def add_item(message: Message):
    if not is_admin(message):
        return
    parts = (message.text or "").partition(" ")[2].split("|", 4)
    if len(parts) < 4:
        await message.answer("Формат: /additem категория|название|цена|остаток|описание")
        return
    try:
        category, title = parts[0].strip(), parts[1].strip()
        price, stock = int(parts[2]), int(parts[3])
        if not category or not title or price < 0 or stock < 0:
            raise ValueError
    except ValueError:
        await message.answer("Проверь категорию, название, цену и остаток.")
        return
    with connect() as db:
        cur = db.execute(
            "INSERT INTO items(category,title,price,stock,delivery) VALUES(?,?,?,?,?)",
            (category, title, price, stock, parts[4] if len(parts) > 4 else ""),
        )
    await message.answer(f"Товар #{cur.lastrowid} добавлен.")


@dp.message(Command("addstock"))
async def add_stock(message: Message):
    if not is_admin(message):
        return
    raw = (message.text or "").partition(" ")[2]
    item_part, sep, secret = raw.partition("|")
    if not sep or not item_part.strip().isdigit() or not secret.strip():
        await message.answer("Формат: /addstock ID_ТОВАРА|данные для выдачи")
        return
    item_id = int(item_part.strip())
    secret = secret.strip()
    with connect() as db:
        db.execute("BEGIN IMMEDIATE")
        item = db.execute("SELECT id FROM items WHERE id=? AND active=1", (item_id,)).fetchone()
        if not item:
            db.rollback()
            await message.answer("Активный товар не найден.")
            return
        db.execute("INSERT INTO item_stock_units(item_id,secret,status,created) VALUES(?,?,'available',?)", (item_id, secret, now()))
        db.execute("UPDATE items SET stock=stock+1 WHERE id=?", (item_id,))
        db.commit()
    await message.answer("Единица товара добавлена в остаток.")


@dp.message(Command("stock"))
async def stock(message: Message):
    if not is_admin(message):
        return
    with connect() as db:
        rows = db.execute(
            """SELECT i.id,i.title,i.stock,
                      SUM(CASE WHEN u.status='available' THEN 1 ELSE 0 END) AS units_available,
                      SUM(CASE WHEN u.status='sold' THEN 1 ELSE 0 END) AS units_sold,
                      SUM(CASE WHEN u.status='refunded' THEN 1 ELSE 0 END) AS units_refunded
               FROM items i LEFT JOIN item_stock_units u ON u.item_id=i.id
               GROUP BY i.id ORDER BY i.id"""
        ).fetchall()
    if not rows:
        await message.answer("Товаров пока нет.")
        return
    lines = []
    for row in rows:
        available = row["units_available"] or 0
        lines.append(
            f"#{row['id']} {row['title']} — общий остаток: {row['stock']}; "
            f"цифровых единиц: {available}, выдано: {row['units_sold'] or 0}, "
            f"списано возвратами: {row['units_refunded'] or 0}"
        )
    await message.answer("\n".join(lines))


@dp.message(Command("paymentissues"))
async def payment_issues(message: Message):
    if not is_admin(message):
        return
    with connect() as db:
        rows = db.execute(
            """SELECT id,tg_id,amount,currency,reason,charge_id,created
               FROM payment_exceptions WHERE resolved_at IS NULL
               ORDER BY id DESC LIMIT 20"""
        ).fetchall()
    if not rows:
        await message.answer("Неразобранных платёжных событий нет.")
        return
    await message.answer(
        "Платёжные события для ручной проверки:\\n" +
        "\\n".join(
            f"#{row['id']} · TG {row['tg_id']} · {row['amount']} {row['currency']} · "
            f"{row['reason']} · charge {row['charge_id'][:10] or '—'} · "
            f"{row['created'][:16]}"
            for row in rows
        ) +
        "\\nЗакрыть после проверки: /resolvepayment ID"
    )


@dp.message(Command("resolvepayment"))
async def resolve_payment_issue(message: Message):
    if not is_admin(message):
        return
    parts = (message.text or "").split()
    if len(parts) != 2 or not parts[1].isdigit():
        await message.answer("Формат: /resolvepayment ID_СОБЫТИЯ")
        return
    with connect() as db:
        cur = db.execute(
            "UPDATE payment_exceptions SET resolved_at=? WHERE id=? AND resolved_at IS NULL",
            (now(), int(parts[1])),
        )
    await message.answer("Событие закрыто. Перед закрытием сверь платёж в Telegram Payments." if cur.rowcount else "Открытое событие не найдено.")


@dp.message(Command("orders"))
async def orders(message: Message):
    if not is_admin(message):
        return
    with connect() as db:
        rows = db.execute(
            """SELECT p.id,p.tg_id,p.title,p.price,p.status,p.created
               FROM purchases p ORDER BY p.id DESC LIMIT 20"""
        ).fetchall()
    if not rows:
        await message.answer("Заказов пока нет.")
        return
    await message.answer("\n".join(
        f"#{row['id']} · TG {row['tg_id']} · {row['title']} · "
        f"{row['price']} ⭐ · {row['status']} · {row['created'][:16]}"
        for row in rows
    ))


@dp.message(Command("credit"))
async def credit(message: Message):
    if not is_admin(message):
        return
    parts = (message.text or "").split()
    if len(parts) != 3 or not parts[1].isdigit() or not parts[2].isdigit():
        await message.answer("Формат: /credit TELEGRAM_ID СУММА")
        return
    user_id, amount = int(parts[1]), int(parts[2])
    if amount < 1:
        await message.answer("Сумма должна быть положительной.")
        return
    with connect() as db:
        db.execute("BEGIN IMMEDIATE")
        cur = db.execute("UPDATE users SET balance=balance+? WHERE tg_id=?",
                         (amount, user_id))
        if cur.rowcount:
            db.execute(
                "INSERT INTO wallet_ledger(tg_id,delta,reason,actor_id,created) VALUES(?,?,?,?,?)",
                (user_id, amount, "admin credit", message.from_user.id, now()),
            )
        db.commit()
    await message.answer("Баланс пополнен." if cur.rowcount else "Пользователь не найден.")


@dp.message(Command("assign"))
async def assign(message: Message):
    if not is_admin(message):
        return
    parts = (message.text or "").split(maxsplit=2)
    raw_number = parts[2].strip() if len(parts) == 3 else ""
    number = normalize_phone(raw_number)
    if len(parts) != 3 or not parts[1].isdigit() or not valid_e164(raw_number) or number != raw_number:
        await message.answer("Формат: /assign TELEGRAM_ID НОМЕР_E164 (например, +12025550123)")
        return
    with connect() as db:
        db.execute("BEGIN IMMEDIATE")
        owner = db.execute(
            "SELECT tg_id FROM users WHERE assigned_number=? AND tg_id<>?",
            (number, int(parts[1])),
        ).fetchone()
        if owner:
            db.rollback()
            await message.answer("Этот номер уже назначен другому пользователю.")
            return
        cur = db.execute("UPDATE users SET assigned_number=? WHERE tg_id=?",
                         (number, int(parts[1])))
        db.commit()
    await message.answer("Номер назначен." if cur.rowcount else "Пользователь не найден.")


@dp.message(Command("refund"))
async def refund(message: Message):
    if not is_admin(message):
        return
    parts = (message.text or "").split()
    if len(parts) != 2 or not parts[1].isdigit():
        await message.answer("Формат: /refund ID_ЗАКАЗА")
        return
    result = refund_purchase(int(parts[1]), message.from_user.id)
    responses = {
        "refunded": "Заказ возвращён: баланс восстановлен, остаток товара возвращён.",
        "already_refunded": "По этому заказу возврат уже выполнен.",
        "not_found": "Заказ не найден.",
        "not_refundable": "Этот заказ нельзя вернуть: неверный статус.",
        "user_missing": "Пользователь заказа не найден; возврат отменён.",
    }
    await message.answer(responses[result])


@dp.message(Command("stats"))
async def stats(message: Message):
    if not is_admin(message):
        return
    with connect() as db:
        users = db.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        orders = db.execute("SELECT COUNT(*) FROM purchases").fetchone()[0]
        volume = db.execute(
            "SELECT COALESCE(SUM(price),0) FROM purchases WHERE status='paid'"
        ).fetchone()[0]
        refunded = db.execute(
            "SELECT COUNT(*) FROM purchases WHERE status='refunded'"
        ).fetchone()[0]
    await message.answer(
        f"Пользователей: {users}\nЗаказов: {orders}\n"
        f"Возвратов: {refunded}\nОборот (без возвратов): {volume} ⭐"
    )

async def otp(request: web.Request):
    if not OTP_SECRET:
        raise web.HTTPServiceUnavailable(text="OTP webhook secret is not configured")
    raw = await request.read()
    timestamp = request.headers.get("X-Telesrv-Timestamp", "")
    signature = request.headers.get("X-Telesrv-Signature", "")
    if not timestamp.isdigit() or abs(int(time.time()) - int(timestamp)) > 300:
        raise web.HTTPUnauthorized()
    expected = "sha256=" + hmac.new(
        OTP_SECRET.encode(), timestamp.encode() + b"." + raw, hashlib.sha256
    ).hexdigest()
    if not hmac.compare_digest(signature, expected):
        raise web.HTTPUnauthorized()
    try:
        payload = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        raise web.HTTPBadRequest()
    if not isinstance(payload, dict):
        raise web.HTTPBadRequest(text="JSON object required")
    delivery_id = payload.get("delivery_id")
    recipient_raw = payload.get("recipient")
    code = payload.get("code")
    if (
        payload.get("version") != "1"
        or not isinstance(delivery_id, str)
        or not re.fullmatch(r"[0-9A-Za-z-]{3,128}", delivery_id)
        or not isinstance(recipient_raw, str)
        or not isinstance(code, str)
        or not re.fullmatch(r"[0-9A-Za-z]{3,32}", code)
    ):
        raise web.HTTPBadRequest(text="Invalid delivery payload")
    recipient = normalize_phone(recipient_raw)
    if not valid_e164(recipient):
        raise web.HTTPBadRequest(text="Invalid recipient")
    expiry = payload.get("expires_in", 0)
    if isinstance(expiry, bool) or not isinstance(expiry, int) or not 0 <= expiry <= 86400:
        raise web.HTTPBadRequest(text="Invalid expires_in")
    with connect() as db:
        # Serialize deduplication and reservation so concurrent retries cannot
        # both pass the SELECT and race on the deliveries primary key.
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT 1 FROM deliveries WHERE id=?", (delivery_id,)).fetchone():
            db.rollback()
            return web.json_response({"accepted": True, "duplicate": True})
        user = db.execute("SELECT tg_id FROM users WHERE phone=?", (recipient,)).fetchone()
        if not user:
            db.rollback()
            return web.json_response(
                {"accepted": False, "error_code": "RECIPIENT_NOT_LINKED", "retryable": False},
                status=400,
            )
        db.execute("INSERT INTO deliveries(id,created) VALUES(?,?)",
                   (delivery_id, int(time.time())))
        db.commit()
    try:
        await bot.send_message(
            user["tg_id"],
            f"🔐 Код входа Boxgram: <code>{html.escape(code)}</code>\n"
            f"Срок действия: {max(0, expiry)//60} мин.",
            parse_mode="HTML",
        )
    except Exception:
        with connect() as db:
            db.execute("DELETE FROM deliveries WHERE id=?", (str(delivery_id),))
        raise web.HTTPServiceUnavailable()
    return web.json_response({"accepted": True, "message_id": str(delivery_id)})


async def health(_request):
    return web.json_response({"ok": True, "service": "boxgram-bot"})


async def main():
    init_db()
    app = web.Application(client_max_size=65536)
    app.router.add_post("/v1/otp/deliveries", otp)
    app.router.add_get("/health", health)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, os.getenv("WEBHOOK_HOST", "127.0.0.1"),
                       int(os.getenv("WEBHOOK_PORT", "2800")))
    await site.start()
    try:
        await dp.start_polling(bot)
    finally:
        await runner.cleanup()
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())
