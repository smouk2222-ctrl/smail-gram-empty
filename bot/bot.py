import asyncio, hashlib, hmac, json, os, re, sqlite3, time
from datetime import datetime, timezone
from aiohttp import web
from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command
from aiogram.types import Message, KeyboardButton, ReplyKeyboardMarkup

TOKEN=os.environ["BOT_TOKEN"]
ADMINS={int(x) for x in os.getenv("ADMIN_IDS","").split(",") if x.strip().isdigit()}
DB=os.getenv("DATABASE_PATH","/opt/boxgram-bot/data.sqlite3")
SECRET=os.getenv("TELESRV_OTP_WEBHOOK_SECRET","")
bot=Bot(TOKEN); dp=Dispatcher()

def conn():
    c=sqlite3.connect(DB); c.row_factory=sqlite3.Row; return c
def phone(s): return "+"+re.sub(r"\\D","",s or "")
def init():
    os.makedirs(os.path.dirname(DB) or ".",exist_ok=True)
    with conn() as c:
        c.executescript("""CREATE TABLE IF NOT EXISTS users(tg_id INTEGER PRIMARY KEY,username TEXT,phone TEXT UNIQUE,assigned_number TEXT,balance INTEGER DEFAULT 0,created TEXT);
        CREATE TABLE IF NOT EXISTS items(id INTEGER PRIMARY KEY,category TEXT,title TEXT,price INTEGER,stock INTEGER,delivery TEXT);
        CREATE TABLE IF NOT EXISTS purchases(id INTEGER PRIMARY KEY,tg_id INTEGER,title TEXT,price INTEGER,delivery TEXT,created TEXT);
        CREATE TABLE IF NOT EXISTS deliveries(id TEXT PRIMARY KEY,created INTEGER);""")
def admin(m): return m.from_user and m.from_user.id in ADMINS
def register(m):
    with conn() as c:
        c.execute("INSERT INTO users(tg_id,username,created) VALUES(?,?,?) ON CONFLICT(tg_id) DO UPDATE SET username=excluded.username",(m.from_user.id,m.from_user.username or "",datetime.now(timezone.utc).isoformat()))
def keyboard():
    return ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text="📱 Привязать номер",request_contact=True)],[KeyboardButton(text="🛍 Магазин"),KeyboardButton(text="💰 Баланс")],[KeyboardButton(text="☎️ Мой номер"),KeyboardButton(text="🧾 Покупки")]],resize_keyboard=True)

@dp.message(Command("start"))
async def start(m):
    register(m); await m.answer("Boxgram Login Bot. Привяжи свой номер кнопкой ниже. Коды входа будут пересылаться сюда только при совпадении номера с получателем OTP от Owpengram.",reply_markup=keyboard())
@dp.message(F.contact)
async def contact(m):
    if not m.contact or m.contact.user_id!=m.from_user.id:
        await m.answer("Отправь именно свой контакт кнопкой."); return
    try:
        with conn() as c: c.execute("UPDATE users SET phone=? WHERE tg_id=?",(phone(m.contact.phone_number),m.from_user.id))
        await m.answer("Номер привязан.")
    except sqlite3.IntegrityError: await m.answer("Этот номер уже привязан к другому Telegram-аккаунту.")
@dp.message(F.text=="💰 Баланс")
async def balance(m):
    with conn() as c: u=c.execute("SELECT balance FROM users WHERE tg_id=?",(m.from_user.id,)).fetchone()
    await m.answer(f"Баланс: {u['balance'] if u else 0} ⭐")
@dp.message(F.text=="☎️ Мой номер")
async def number(m):
    with conn() as c: u=c.execute("SELECT phone,assigned_number FROM users WHERE tg_id=?",(m.from_user.id,)).fetchone()
    await m.answer("Контакт: "+(u["phone"] or "не привязан")+"\nНомер Boxgram: "+(u["assigned_number"] or "не назначен") if u else "Нажми /start.")
@dp.message(F.text=="🛍 Магазин")
@dp.message(Command("shop"))
async def shop(m):
    with conn() as c: rows=c.execute("SELECT id,category,title,price,stock FROM items ORDER BY id").fetchall()
    await m.answer("\n".join([f"#{x['id']} [{x['category']}] {x['title']} — {x['price']} ⭐ (остаток {x['stock']})" for x in rows])+"\nПокупка: /buy ID" if rows else "Каталог пока пуст.")
@dp.message(Command("buy"))
async def buy(m):
    p=(m.text or "").split()
    if len(p)!=2 or not p[1].isdigit(): await m.answer("Формат: /buy ID"); return
    with conn() as c:
        c.execute("BEGIN IMMEDIATE"); u=c.execute("SELECT balance FROM users WHERE tg_id=?",(m.from_user.id,)).fetchone(); x=c.execute("SELECT * FROM items WHERE id=?",(int(p[1]),)).fetchone()
        if not x or x["stock"]<1: c.rollback(); await m.answer("Нет в наличии."); return
        if not u or u["balance"]<x["price"]: c.rollback(); await m.answer("Недостаточно средств."); return
        c.execute("UPDATE users SET balance=balance-? WHERE tg_id=?",(x["price"],m.from_user.id)); c.execute("UPDATE items SET stock=stock-1 WHERE id=?",(x["id"],))
        c.execute("INSERT INTO purchases(tg_id,title,price,delivery,created) VALUES(?,?,?,?,?)",(m.from_user.id,x["title"],x["price"],x["delivery"],datetime.now(timezone.utc).isoformat())); c.commit()
    await m.answer("Покупка оформлена.\n"+(x["delivery"] or "Ожидай выдачи администратором."))
@dp.message(F.text=="🧾 Покупки")
@dp.message(Command("history"))
async def history(m):
    with conn() as c: rows=c.execute("SELECT title,price,created FROM purchases WHERE tg_id=? ORDER BY id DESC LIMIT 20",(m.from_user.id,)).fetchall()
    await m.answer("\n".join(f"{x['title']} — {x['price']} ⭐ ({x['created'][:10]})" for x in rows) or "Покупок нет.")
@dp.message(Command("additem"))
async def additem(m):
    if not admin(m): return
    p=(m.text or "").partition(" ")[2].split("|",4)
    if len(p)<4: await m.answer("Формат: /additem категория|название|цена|остаток|текст_выдачи"); return
    try: category,title,price,stock=p[0].strip(),p[1].strip(),int(p[2]),int(p[3])
    except ValueError: await m.answer("Цена и остаток должны быть числами."); return
    with conn() as c: cur=c.execute("INSERT INTO items(category,title,price,stock,delivery) VALUES(?,?,?,?,?)",(category,title,price,stock,p[4] if len(p)>4 else ""))
    await m.answer(f"Товар #{cur.lastrowid} добавлен.")
@dp.message(Command("credit"))
async def credit(m):
    if not admin(m): return
    p=(m.text or "").split()
    if len(p)!=3 or not p[1].isdigit() or not p[2].isdigit(): await m.answer("Формат: /credit TELEGRAM_ID СУММА"); return
    with conn() as c: cur=c.execute("UPDATE users SET balance=balance+? WHERE tg_id=?",(int(p[2]),int(p[1])))
    await m.answer("Баланс пополнен." if cur.rowcount else "Пользователь не найден.")
@dp.message(Command("assign"))
async def assign(m):
    if not admin(m): return
    p=(m.text or "").split(maxsplit=2)
    if len(p)!=3 or not p[1].isdigit(): await m.answer("Формат: /assign TELEGRAM_ID РЕАЛЬНЫЙ_НОМЕР"); return
    with conn() as c: cur=c.execute("UPDATE users SET assigned_number=? WHERE tg_id=?",(phone(p[2]),int(p[1])))
    await m.answer("Назначено." if cur.rowcount else "Пользователь не найден.")

async def otp(req):
    raw=await req.read()
    if SECRET:
        ts=req.headers.get("X-Telesrv-Timestamp",""); sig=req.headers.get("X-Telesrv-Signature","")
        if not ts.isdigit() or abs(int(time.time())-int(ts))>300: raise web.HTTPUnauthorized()
        digest=hmac.new(SECRET.encode(),ts.encode()+b"."+raw,hashlib.sha256).hexdigest()
        if not hmac.compare_digest(sig,"sha256="+digest): raise web.HTTPUnauthorized()
    try: d=json.loads(raw)
    except Exception: raise web.HTTPBadRequest()
    if d.get("version")!="1" or not d.get("delivery_id") or not d.get("code"): raise web.HTTPBadRequest()
    with conn() as c:
        if c.execute("SELECT 1 FROM deliveries WHERE id=?",(d["delivery_id"],)).fetchone(): return web.json_response({"accepted":True,"message_id":"duplicate"})
        u=c.execute("SELECT tg_id FROM users WHERE phone=?",(phone(d.get("recipient","")),)).fetchone()
        if not u: return web.json_response({"accepted":False,"error_code":"RECIPIENT_NOT_LINKED","retryable":False},status=400)
        c.execute("INSERT INTO deliveries VALUES(?,?)",(d["delivery_id"],int(time.time())))
    try: await bot.send_message(u["tg_id"],f"🔐 Код входа Boxgram: <code>{d['code']}</code>\nСрок действия: {int(d.get('expires_in',0))//60} мин.",parse_mode="HTML")
    except Exception:
        with conn() as c: c.execute("DELETE FROM deliveries WHERE id=?",(d["delivery_id"],))
        raise web.HTTPServiceUnavailable()
    return web.json_response({"accepted":True,"message_id":str(d["delivery_id"])})
async def health(_): return web.json_response({"ok":True})
async def main():
    init(); app=web.Application(client_max_size=65536); app.router.add_post("/v1/otp/deliveries",otp); app.router.add_get("/health",health)
    runner=web.AppRunner(app); await runner.setup(); await web.TCPSite(runner,os.getenv("WEBHOOK_HOST","127.0.0.1"),int(os.getenv("WEBHOOK_PORT","2800"))).start()
    await dp.start_polling(bot)
if __name__=="__main__": asyncio.run(main())
