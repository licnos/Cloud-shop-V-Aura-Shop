import asyncio
import base64
import json
import logging
import os
import sys
import time

import aiohttp
from aiogram import Bot, Dispatcher, types, F
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (ReplyKeyboardMarkup, KeyboardButton,
                           InlineKeyboardMarkup, InlineKeyboardButton, WebAppInfo)

# --- Настройки из переменных окружения (задаются в панели хостинга) ---
TOKEN = os.getenv("BOT_TOKEN", "")
GITHUB_TOKEN = os.getenv("GITHUB_TOKEN", "")
GITHUB_REPO = "licnos/Cloud-shop-V-Aura-Shop"
PAGES_BASE = "https://licnos.github.io/Cloud-shop-V-Aura-Shop"
WEB_APP_URL = PAGES_BASE + "/"

OWNER_IDS = [7104234275, 6771466053]
ADMINS_DEFAULT = OWNER_IDS + [6771466053]

PRODUCTS_FILE = "products.json"
STREETS_FILE = "streets.json"
ORDERS_FILE = "orders.json"
ADMINS_FILE = "admins.json"
PROMO_FILE = "promocodes.json"
REVIEWS_FILE = "reviews.json"
NOTIFY_FILE = "notify.json"

STATUSES = ["новый", "в сборке", "в пути", "выполнен"]
STATUS_ICONS = {"новый": "🆕", "в сборке": "🧰", "в пути": "🚚", "выполнен": "✅", "отменён": "🚫"}

bot = Bot(token=TOKEN)
dp = Dispatcher()
session = None


def load_json(path, default):
    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return default
    return default


def save_json(path, data):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)


def norm_streets(raw):
    out = []
    for s in raw:
        if isinstance(s, str):
            out.append({"name": s, "min": 0, "max": 50})
        elif isinstance(s, dict):
            out.append({"name": s.get("name", "—"),
                        "min": int(s.get("min", s.get("delivery", 0))),
                        "max": int(s.get("max", s.get("delivery", 50)))})
    return out


products = load_json(PRODUCTS_FILE, [])
streets = norm_streets(load_json(STREETS_FILE, [
    {"name": "Российская", "min": 0, "max": 0},
    {"name": "Чоппа", "min": 10, "max": 100},
]))
orders = load_json(ORDERS_FILE, [])
admins = load_json(ADMINS_FILE, ADMINS_DEFAULT)
promo = load_json(PROMO_FILE, {})
reviews = load_json(REVIEWS_FILE, {})
notify = load_json(NOTIFY_FILE, {})


def is_admin(uid):
    return uid in admins


def street_names():
    return [s["name"] for s in streets]


def fl_stock(f, st):
    return int((f.get("stock") or {}).get(st, 0))


def is_preorder(fl):
    return "предзаказ" in str(fl or "").lower()


async def gh_upload(path, data_bytes):
    url = f"https://api.github.com/repos/{GITHUB_REPO}/contents/{path}"
    headers = {"Authorization": f"Bearer {GITHUB_TOKEN}",
               "Accept": "application/vnd.github+json"}
    try:
        async with session.get(url, headers=headers) as r:
            sha = (await r.json()).get("sha") if r.status == 200 else None
        body = {"message": "bot update " + path,
                "content": base64.b64encode(data_bytes).decode()}
        if sha:
            body["sha"] = sha
        async with session.put(url, headers=headers, json=body) as r:
            if r.status not in (200, 201):
                logging.error("GitHub error: " + await r.text())
                return False
            return True
    except Exception as e:
        logging.error(f"GitHub error: {e}")
        return False


async def push_products():
    return await gh_upload("products.json",
        json.dumps(products, ensure_ascii=False, indent=1).encode("utf-8"))


async def push_streets():
    return await gh_upload("streets.json",
        json.dumps(streets, ensure_ascii=False, indent=1).encode("utf-8"))


async def push_promo():
    return await gh_upload("promocodes.json",
        json.dumps(promo, ensure_ascii=False, indent=1).encode("utf-8"))


async def push_orders():
    return await gh_upload("orders.json",
        json.dumps(orders, ensure_ascii=False, indent=1).encode("utf-8"))


async def push_reviews():
    return await gh_upload("reviews.json",
        json.dumps(reviews, ensure_ascii=False, indent=1).encode("utf-8"))


async def push_notify():
    return await gh_upload("notify.json",
        json.dumps(notify, ensure_ascii=False, indent=1).encode("utf-8"))


async def notify_restock(code, flavor_name, p_name, street):
    """Пишем всем, кто просил сообщить о поступлении, и чистим их из списка."""
    key = f"{code}:{flavor_name}"
    users = notify.pop(key, [])
    save_json(NOTIFY_FILE, notify)
    await push_notify()
    sent = 0
    for uid in users:
        try:
            await bot.send_message(int(uid),
                f"🔔 {p_name} · «{flavor_name}» снова в наличии на «{street}»!\n"
                f"Успей — «🛒 Открыть магазин» 💜")
            sent += 1
        except Exception:
            pass
    return sent


async def download_photo(file_id):
    f = await bot.get_file(file_id)
    url = f"https://api.telegram.org/file/bot{TOKEN}/{f.file_path}"
    async with session.get(url) as r:
        return await r.read()


class AddProduct(StatesGroup):
    street = State()
    photo = State()
    name = State()
    price = State()
    flavors = State()
    stock = State()


class AddStreet(StatesGroup):
    name = State()
    delivery = State()


class Restock(StatesGroup):
    qty = State()


class Support(StatesGroup):
    wait = State()


class AdminReply(StatesGroup):
    wait = State()


class FindOrder(StatesGroup):
    wait = State()


support_targets = {}


@dp.message(Command("start"))
async def start_cmd(m: types.Message):
    rows = [
        [KeyboardButton(text="🛒 Открыть магазин", web_app=WebAppInfo(url=WEB_APP_URL))],
        [KeyboardButton(text="📦 Каталог"), KeyboardButton(text="🎟 Мои промокоды")],
        [KeyboardButton(text="📦 Мои заказы")],
    ]
    if is_admin(m.from_user.id):
        rows.append([KeyboardButton(text="⚙️ Управление"), KeyboardButton(text="ℹ️ Инфо")])
    else:
        rows.append([KeyboardButton(text="ℹ️ Инфо")])
    rows.append([KeyboardButton(text="💬 Поддержка")])
    await m.answer(
        "✨ Добро пожаловать в Libirny Shop! ✨\n\n"
        "🛒 Магазин — витрина с товарами\n"
        "📦 Каталог — что есть в наличии\n"
        "📦 Мои заказы — статус твоих заказов\n"
        "🎟 Мои промокоды — твои скидки\n"
        "ℹ️ Инфо — доставка и контакты\n"
        "💬 Поддержка — задай вопрос менеджеру",
        reply_markup=ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True))


@dp.message(Command("id"))
async def id_cmd(m: types.Message):
    await m.answer(f"Твой ID: `{m.from_user.id}`", parse_mode="Markdown")


@dp.message(Command("addadmin"))
async def addadmin_cmd(m: types.Message):
    if m.from_user.id not in OWNER_IDS:
        return
    parts = (m.text or "").split()
    if len(parts) != 2 or not parts[1].isdigit():
        return await m.answer("Формат: /addadmin 123456789")
    uid = int(parts[1])
    if uid in admins:
        return await m.answer("Этот ID уже админ.")
    admins.append(uid)
    save_json(ADMINS_FILE, admins)
    await m.answer(f"✅ ID {uid} теперь админ.")


# --- Поддержка ---
async def open_support(m: types.Message, state: FSMContext):
    await state.set_state(Support.wait)
    await m.answer("💬 Напиши свой вопрос одним сообщением — передам менеджерам, ответ придёт сюда же.")


@dp.message(Command("support"))
async def support_cmd(m: types.Message, state: FSMContext):
    if is_admin(m.from_user.id):
        return await m.answer("Ты админ — клиенты пишут тебе, а не наоборот 🙂")
    await open_support(m, state)


@dp.message(F.text == "💬 Поддержка")
async def support_btn(m: types.Message, state: FSMContext):
    if is_admin(m.from_user.id):
        return await m.answer("Ты админ — клиенты пишут тебе, а не наоборот 🙂")
    await open_support(m, state)


@dp.message(Support.wait)
async def support_question(m: types.Message, state: FSMContext):
    uid = m.from_user.id
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="Ответить", callback_data=f"suprep:{uid}")]])
    sent = 0
    for aid in admins:
        try:
            await bot.send_message(aid,
                f"💬 Вопрос от {m.from_user.full_name} (ID: {uid}):\n\n{m.text}",
                reply_markup=kb)
            sent += 1
        except Exception:
            pass
    await state.clear()
    if sent:
        await m.answer("✅ Вопрос отправлен менеджерам — ответ придёт сюда же.")
    else:
        await m.answer("❌ Не смог передать вопрос — попробуй позже.")


@dp.callback_query(F.data.startswith("suprep:"))
async def support_reply_cb(c: types.CallbackQuery, state: FSMContext):
    uid = int(c.data.split(":", 1)[1])
    support_targets[c.from_user.id] = uid
    await state.set_state(AdminReply.wait)
    await c.message.answer(f"✏️ Пиши ответ для клиента ID {uid} одним сообщением:")
    await c.answer()


@dp.message(AdminReply.wait)
async def support_reply_send(m: types.Message, state: FSMContext):
    uid = support_targets.pop(m.from_user.id, None)
    await state.clear()
    if not uid:
        return await m.answer("Не нашёл, кому отвечать — нажми «Ответить» под вопросом ещё раз.")
    try:
        await bot.send_message(uid, f"💬 Поддержка Libirny Shop:\n\n{m.text}")
        await m.answer("✅ Ответ отправлен клиенту.")
    except Exception:
        await m.answer("❌ Не смог отправить — клиент не писал боту первым.")


@dp.message(F.text == "📦 Каталог")
async def catalog_btn(m: types.Message):
    if not products:
        return await m.answer("Товаров пока нет — скоро добавим!")
    lines = []
    for p in products:
        s = f"• {p['name']} — {p['price']} ₽ ({p.get('cat', '—')}, 📍 {', '.join(p.get('streets', []) or ['—'])})"
        if p.get("flavors"):
            fl = []
            for f in p["flavors"]:
                per = ", ".join(f"{st} ×{fl_stock(f, st)}"
                                for st in p.get("streets", []) if fl_stock(f, st) > 0)
                if is_preorder(f["name"]):
                    fl.append(f"{f['name']}: ⏳ под заказ (4–5 дней)")
                else:
                    fl.append(f"{f['name']}: {per or 'нет в наличии'}")
            s += "\n   🎯 " + "; ".join(fl)
        lines.append(s)
    await m.answer("📦 Каталог:\n\n" + "\n".join(lines) +
                   "\n\nЧтобы оформить заказ — жми «🛒 Открыть магазин».")


@dp.message(F.text == "🎟 Мои промокоды")
async def promo_btn(m: types.Message):
    mine = [(c, d) for c, d in promo.items() if d.get("user_id") == m.from_user.id]
    if not mine:
        return await m.answer("🎟 Промокодов пока нет.")
    lines = []
    for c, d in mine:
        mark = "✅ использован" if d.get("used") else "🟢 активен"
        lines.append(f"• `{c}` — скидка {d.get('percent', 0)}% ({mark}, от {d.get('created', '—')})")
    await m.answer("🎟 Твои промокоды:\n\n" + "\n".join(lines) +
                   "\n\nВводи код в корзине сайта — скидка применится сама.",
                   parse_mode="Markdown")


@dp.message(F.text == "ℹ️ Инфо")
async def info_btn(m: types.Message):
    st = "\n".join(f"📍 {s['name']} — " + ("бесплатно" if s["min"] == 0 and s["max"] == 0
                   else f"{s['min']}–{s['max']} ₽ (по расстоянию)") for s in streets)
    await m.answer("ℹ️ Libirny Shop\n\n🚚 Доставка:\n" + (st or "пока не задана") +
                   "\n🏠 Самовывоз с точки наличия — бесплатно\n"
                   "💧 Жижки и 💨 подики — каталог 18+\n"
                   "💬 Вопросы — кнопка «Поддержка» или /support!")


# --- Заказ с сайта ---
@dp.message(F.web_app_data)
async def web_order(m: types.Message):
    try:
        o = json.loads(m.web_app_data.data)
    except Exception:
        return await m.answer("📦 Пришла кривая заявка — напиши менеджеру вручную.")

    uid = m.from_user.id

    # --- Отзыв с сайта ---
    if o.get("type") == "review":
        code = str(o.get("code") or "").strip()
        try:
            stars = int(o.get("stars", 0))
        except (TypeError, ValueError):
            stars = 0
        text = str(o.get("text") or "").strip()[:500]
        author = (str(o.get("author") or "").strip() or "Аноним")[:80]
        if not code or not (1 <= stars <= 5):
            return await m.answer("⚠️ Отзыв не сохранился — нужны звёзды от 1 до 5 и товар.")
        reviews.setdefault(code, [])
        reviews[code].append({"stars": stars,
                              "text": text,
                              "author": author,
                              "ts": time.strftime("%Y-%m-%d %H:%M")})
        save_json(REVIEWS_FILE, reviews)
        await push_reviews()
        for aid in admins:
            try:
                await bot.send_message(aid,
                    f"💬 Новый отзыв ⭐{stars} на «{o.get('name') or code}» от {author}:\n{text or '—'}")
            except Exception:
                pass
        return await m.answer("✅ Отзыв сохранён — спасибо! 💛")

    # --- Отмена заказа с сайта ---
    if o.get("type") == "cancel":
        oid = str(o.get("oid") or o.get("id") or "")
        ordr = next((x for x in orders
                     if str(x.get("oid")) == oid and x.get("user_id") in (None, uid)), None)
        if not ordr:
            return await m.answer("📦 Заказ не найден 🤔")
        st = ordr.get("status", "новый")
        if st in ("в пути", "выполнен", "отменён"):
            return await m.answer(f"❌ Заказ №{oid} уже «{st}» — отменить нельзя.")
        ordr["status"] = "отменён"
        save_json(ORDERS_FILE, orders)
        await push_orders()
        for aid in admins:
            try:
                await bot.send_message(aid, f"🚫 Клиент {m.from_user.full_name} (ID: {uid}) отменил заказ №{oid}")
            except Exception:
                pass
        return await m.answer(f"✅ Заказ №{oid} отменён. Можно оформить новый!")

    # --- Подписка «сообщи, когда появится» ---
    if o.get("type") == "notify":
        pcode = str(o.get("code") or "").strip()
        flavor = str(o.get("flavor") or "").strip()
        if not pcode:
            return await m.answer("⚠️ Не понял, о каком товаре напомнить 🤔")
        key = f"{pcode}:{flavor}"
        users = notify.setdefault(key, [])
        if uid in users:
            return await m.answer("🔔 Ты уже в списке — напишу, как только появится!")
        users.append(uid)
        save_json(NOTIFY_FILE, notify)
        await push_notify()
        return await m.answer("🔔 Записал! Напишу, когда «" + str(o.get('name') or pcode) +
                              (f" · {flavor}" if flavor else "") + "» появится в наличии.")

    # --- Проверка промокода из корзины ---
    if o.get("type") == "promocheck":
        pcode = str(o.get("code") or "").strip().upper()
        d = promo.get(pcode)
        if d and d.get("used"):
            return await m.answer(f"⚠️ Промокод {pcode} уже использован.")
        if d and d.get("user_id") != uid:
            return await m.answer(f"⚠️ Промокод {pcode} выдан другому человеку.")
        if d:
            return await m.answer(f"🎟 Промокод {pcode} действителен: скидка {d.get('percent', 0)}%.\n"
                                  "Введи его в корзине — применится при заказе.")
        return await m.answer(f"⚠️ Промокод {pcode} не найден. Проверь написание.")

    # --- Смена остатков с сайта (админка) ---
    if o.get("type") == "stock":
        if not is_admin(uid):
            return await m.answer("⛔ Менять остатки может только админ.")
        notes, refilled = [], []
        for u in (o.get("updates") or []):
            p = next((x for x in products if x.get("code") == u.get("code")), None)
            if not p:
                continue
            st = str(u.get("street") or "—")
            fl = str(u.get("flavor") or "")
            try:
                q = max(0, int(u.get("qty", 0)))
            except (TypeError, ValueError):
                q = 0
            f = next((x for x in p.get("flavors", []) if x.get("name") == fl), None)
            if not f:
                continue
            was = fl_stock(f, st)
            f.setdefault("stock", {})[st] = q
            notes.append(f"• {p['name']} · {fl} @ {st}: {was} → {q}")
            if was <= 0 < q:
                refilled.append((p, f, st))
        if not notes:
            return await m.answer("⚠️ Не нашёл ни одного вкуса для правки.")
        save_json(PRODUCTS_FILE, products)
        await push_products()
        for p, f, st in refilled:
            await notify_restock(p["code"], f["name"], p["name"], st)
        return await m.answer("✅ Остатки обновлены:\n" + "\n".join(notes[:20]))

    oid = str(int(time.time() * 1000))
    code = (o.get("promo") or "").strip().upper()
    used_promo = None
    promo_ok = False
    d = None

    if code:
        d = promo.get(code)
        if d and not d.get("used") and d.get("user_id") == uid:
            d["used"] = True
            promo_ok = True
            used_promo = f"🎟 Промокод {code} применён: −{d.get('percent')}%"
        else:
            used_promo = f"⚠️ Промокод {code} недействителен (чужой или уже использован)"

    lines = []
    for i in o.get("items", []):
        fl = f" · 🎯 {i['flavor']} ({i.get('street', '—')})" if i.get("flavor") else ""
        if is_preorder(i.get("flavor")):
            fl += " ⏳ (4–5 дней)"
        lines.append(f"• {i['name']} × {i['qty']} — {i['price']} ₽{fl}")

    prize = o.get("applied_prize") or {}
    is_pick = str(o.get("order", "")).startswith("самовывоз")
    free_dev = (not is_pick) and prize.get("id") == "free_delivery"
    delivery_val = 0 if free_dev else (o.get("delivery", 0) or 0)

    if str(o.get("order", "")).startswith("самовывоз"):
        head = f"📦 Новый заказ №{oid}!\n\n🏠 {o.get('order')}\n\n" + "\n".join(lines)
        dev_line = "🏠 Самовывоз: бесплатно"
    else:
        km = o.get("km")
        km_s = f" ({km} км)" if km is not None else ""
        head = (f"📦 Новый заказ №{oid}!\n\n🚚 Доставка{km_s}\n📍 Точка отгрузки: {o.get('shop') or '—'}\n"
                f"🏠 Адрес: {o.get('address', '—')}\n\n" + "\n".join(lines))
        dev_line = "🚚 Доставка: 🎁 бесплатная (приз рулетки)" if free_dev else f"🚚 Доставка: {o.get('delivery', 0)} ₽"

    text = (head + f"\n\n💵 Товары: {o.get('total', 0)} ₽\n{dev_line}\n"
            f"💰 Итого: {o.get('total', 0) + delivery_val} ₽\n"
            f"🆕 Статус: новый\n"
            f"👤 {o.get('name', '—')}\n📞 {o.get('phone', '—')}")
    if used_promo:
        text += f"\n\n{used_promo}"
    if free_dev:
        text += "\n🎁 Доставка засчитана бесплатно — приз рулетки 🎰"
    note_txt = str(o.get("note") or o.get("flavor") or "").strip()
    if note_txt:
        text += f"\n👅 Примечание: {note_txt}"
    text += f"\n\nОт: {m.from_user.full_name} (ID: {uid})"

    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✅ Принять", callback_data=f"ordacc:{oid}"),
         InlineKeyboardButton(text="📞 Телефон", callback_data=f"ordtel:{oid}")]])
    for aid in admins:
        try:
            await bot.send_message(aid, text, reply_markup=kb)
        except Exception:
            pass

    orders.append({"ts": time.strftime("%Y-%m-%d %H:%M"),
                   "oid": oid,
                   "status": "новый",
                   "type": o.get("order", "доставка"),
                   "address": o.get("address", ""),
                   "total": o.get("total", 0),
                   "delivery": delivery_val,
                   "user_id": uid,
                   "name": o.get("name", ""),
                   "phone": o.get("phone", ""),
                   "promo": code if promo_ok else None,
                   "items": o.get("items", [])})
    save_json(ORDERS_FILE, orders)
    await push_orders()
    if promo_ok:
        save_json(PROMO_FILE, promo)
        await push_promo()

    reply = f"✅ Заказ №{oid} принят! Менеджер скоро свяжется с тобой.\n🆕 Статус: новый (следить — в «📜 Мои заказы» на сайте)."
    if used_promo:
        reply += "\n" + used_promo
    await m.answer(reply)


@dp.message(F.text == "📦 Мои заказы")
@dp.message(Command("orders"))
async def my_orders(m: types.Message):
    uid = m.from_user.id
    mine = [o for o in orders if str(o.get("user_id")) == str(uid)][-7:]
    if not mine:
        return await m.answer("📦 Заказов пока нет. Открой магазин и оформи первый!")
    lines = []
    for o in reversed(mine):
        ic = STATUS_ICONS.get(o.get("status", "новый"), "🆕")
        its = ", ".join((i.get("name", "") + (" · " + i["flavor"] if i.get("flavor") else ""))
                        for i in (o.get("items") or [])[:3])
        lines.append(f"{ic} №{o.get('oid', '—')} · {o.get('status', 'новый')} · {o.get('total', 0)} ₽\n   {its or '—'}")
    await m.answer("📦 Твои последние заказы:\n\n" + "\n\n".join(lines))


@dp.message(Command("help"))
async def help_cmd(m: types.Message):
    txt = ("ℹ️ Libirny Shop:\n"
           "🛒 «Открыть магазин» — витрина и корзина\n"
           "📦 Мои заказы — статусы последних заказов\n"
           "🎟 Мои промокоды — твои скидки\n"
           "💬 Поддержка — вопрос менеджеру\n"
           "/id — твой ID")
    if is_admin(m.from_user.id):
        txt += ("\n\n⚙️ Админ: «⚙️ Управление» — панель\n"
                "📈 /rev — выручка\n"
                "/orders — мои заказы")
    await m.answer(txt)


# --- Админка ---
@dp.message(F.text == "⚙️ Управление")
async def admin_menu(m: types.Message):
    if not is_admin(m.from_user.id):
        return
    new_cnt = sum(1 for o in orders if o.get("status", "новый") == "новый")
    label = "🚚 Заказы" + (f" · {new_cnt} новых" if new_cnt else "")
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=label, callback_data="ords")],
        [InlineKeyboardButton(text="➕ Добавить товар", callback_data="add"),
         InlineKeyboardButton(text="💊 Пополнить вкус", callback_data="restock")],
        [InlineKeyboardButton(text="📍 Добавить улицу", callback_data="addst")],
        [InlineKeyboardButton(text="🗑 Удалить товар", callback_data="dellist"),
         InlineKeyboardButton(text="📦 Список товаров", callback_data="prolist")],
        [InlineKeyboardButton(text="📊 Статистика", callback_data="stats"),
         InlineKeyboardButton(text="📈 Выручка", callback_data="rev")],
    ])
    await m.answer("Панель управления:", reply_markup=kb)


# --- Заказы: хаб, карточка, поиск, массовые статусы, очистка ---
def order_card_text(o):
    oid = o.get("oid", "—")
    lines = []
    for it in o.get("items", []):
        s = f"• {it.get('name', '—')} × {it.get('qty', 1)} — {it.get('price', 0)} ₽"
        fl = it.get("flavor")
        if fl:
            s += f"\n   🎯 {fl}"
            if is_preorder(fl):
                s += " (⏳ 4–5 дней)"
        if it.get("street"):
            s += f" · 📍 {it['street']}"
        lines.append(s)
    its = "\n".join(lines) or "—"
    pickup = str(o.get("type", "")).startswith("самовывоз")
    kind = "🏠 Самовывоз" if pickup else "🚚 Доставка"
    addr = "" if pickup else f"\n🏠 Адрес: {o.get('address', '—')}"
    tot = o.get("total", 0)
    dev = o.get("delivery", 0) or 0
    if pickup:
        devline = "🏠 Самовывоз: бесплатно"
    elif dev == 0:
        devline = "🚚 Доставка: 🎁 бесплатная (приз рулетки)"
    else:
        devline = f"🚚 Доставка: {dev} ₽"
    promo = f"\n🎟 Промокод: {o['promo']}" if o.get("promo") else ""
    rv = f"\n⭐ Оценка: {o['review']}/5" if o.get("review") else ""
    return (f"📦 Заказ №{oid}\n"
            f"{STATUS_ICONS.get(o.get('status', 'новый'), '🆕')} Статус: {o.get('status', 'новый')}\n"
            f"🕒 {o.get('ts', '—')}\n"
            f"{kind}{addr}\n\n{its}\n\n"
            f"💵 Товары: {tot} ₽\n{devline}\n💰 Итого: {tot + dev} ₽{promo}{rv}\n"
            f"👤 {o.get('name', '—')} (ID: {o.get('user_id', '—')})\n📞 {o.get('phone', '—')}")


def order_kb(i, o):
    oid = o.get("oid", "—")
    btns = [InlineKeyboardButton(text=f"{STATUS_ICONS[s]} {s}", callback_data=f"ordset:{i}:{n}")
            for n, s in enumerate(STATUSES)]
    rows = [btns[k:k + 2] for k in range(0, len(btns), 2)]
    rows.append([InlineKeyboardButton(text="📞 Телефон", callback_data=f"ordtel:{oid}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


@dp.callback_query(F.data == "ords")
async def ords_hub(c: types.CallbackQuery):
    await c.answer()
    if not orders:
        return await c.message.answer("Заказов пока нет.")
    new_cnt = sum(1 for o in orders if o.get("status", "новый") == "новый")
    act_cnt = sum(1 for o in orders if o.get("status", "новый") in ("новый", "в сборке", "в пути"))
    rows = [[InlineKeyboardButton(text="🔍 Найти по номеру", callback_data="ordfind")]]
    if new_cnt:
        rows.append([InlineKeyboardButton(text=f"🧰 Все новые → в сборке ({new_cnt})", callback_data="mass:1")])
    if act_cnt:
        rows.append([InlineKeyboardButton(text=f"🚚 Все активные → в пути ({act_cnt})", callback_data="mass:2"),
                     InlineKeyboardButton(text=f"✅ Все активные → выполнен ({act_cnt})", callback_data="mass:3")])
    rows.append([InlineKeyboardButton(text=f"🗑 Очистить заказы ({len(orders)})", callback_data="ordclr")])
    for i in range(len(orders) - 1, max(-1, len(orders) - 11), -1):
        o = orders[i]
        oid = o.get("oid", "#" + str(i + 1))
        label = f"{STATUS_ICONS.get(o.get('status', 'новый'), '🆕')} №{oid} · {o.get('total', 0)} ₽"
        rows.append([InlineKeyboardButton(text=label, callback_data=f"ordst:{i}")])
    await c.message.answer(
        "🚚 Заказы — всё в одном месте.\n\nПоследние 10 — тапни по номеру,\n"
        "чтобы открыть карточку и сменить статус:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))


@dp.callback_query(F.data.startswith("ordst:"))
async def ords_pick(c: types.CallbackQuery):
    i = int(c.data.split(":", 1)[1])
    if not (0 <= i < len(orders)):
        return await c.answer("Заказ не найден", show_alert=True)
    o = orders[i]
    await c.message.answer(order_card_text(o) + "\n\nВыбери статус:", reply_markup=order_kb(i, o))
    await c.answer()


@dp.callback_query(F.data == "ordfind")
async def ordfind_start(c: types.CallbackQuery, state: FSMContext):
    await state.set_state(FindOrder.wait)
    await c.message.answer("🔍 Напиши номер заказа цифрами\n(можно только последние — например 300 вместо 1766300):")
    await c.answer()


@dp.message(FindOrder.wait)
async def ordfind_go(m: types.Message, state: FSMContext):
    q = (m.text or "").strip().lstrip("#№ ")
    await state.clear()
    if not q.isdigit():
        return await m.answer("Номер состоит из цифр — попробуй ещё раз:\nУправление → Заказы → Найти по номеру.")
    hits = [(i, o) for i, o in enumerate(orders) if str(o.get("oid", "")).endswith(q)]
    if not hits:
        hits = [(i, o) for i, o in enumerate(orders) if q in str(o.get("oid", ""))]
    if not hits:
        return await m.answer(f"🔍 Заказ с номером {q} не найден — проверь цифры.")
    if len(hits) == 1:
        i, o = hits[0]
        return await m.answer(order_card_text(o) + "\n\nВыбери статус:", reply_markup=order_kb(i, o))
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=f"{STATUS_ICONS.get(o.get('status', 'новый'), '🆕')} №{o.get('oid')} · {o.get('total', 0)} ₽",
                              callback_data=f"ordst:{i}")]
        for i, o in hits[:10]])
    await m.answer(f"🔍 Нашёл {len(hits)} подходящих — уточни:", reply_markup=kb)


def mass_targets(step):
    if step == "1":
        return [o for o in orders if o.get("status", "новый") == "новый"], "в сборке"
    if step == "2":
        return [o for o in orders if o.get("status", "новый") in ("новый", "в сборке")], "в пути"
    return [o for o in orders if o.get("status", "новый") in ("новый", "в сборке", "в пути")], "выполнен"


@dp.callback_query(F.data.startswith("mass:"))
async def mass_ask(c: types.CallbackQuery):
    step = c.data.split(":", 1)[1]
    sel, new = mass_targets(step)
    if not sel:
        return await c.answer("Подходящих заказов нет", show_alert=True)
    oids = ", ".join("№" + str(o.get("oid", "?")) for o in sel[:12])
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=f"✅ Перевести {len(sel)} шт → {new}", callback_data=f"massgo:{step}")],
        [InlineKeyboardButton(text="❌ Отмена", callback_data="mass:no")]])
    await c.message.answer(
        f"Перевести {len(sel)} заказов в «{new}»?\n{oids}" +
        ("\n…и ещё" if len(sel) > 12 else "") +
        "\n\nКаждому клиенту уйдёт уведомление.", reply_markup=kb)
    await c.answer()


@dp.callback_query(F.data.startswith("massgo:"))
async def mass_go(c: types.CallbackQuery):
    step = c.data.split(":", 1)[1]
    sel, new = mass_targets(step)
    if not sel:
        return await c.answer("Подходящих заказов нет", show_alert=True)
    for o in sel:
        o["status"] = new
        if new == "выполнен" and not o.get("done_ts"):
            o["done_ts"] = time.strftime("%Y-%m-%d %H:%M")
    save_json(ORDERS_FILE, orders)
    ok = await push_orders()
    notified = 0
    for o in sel:
        uid = o.get("user_id")
        if not uid:
            continue
        try:
            if new == "выполнен":
                kb = InlineKeyboardMarkup(inline_keyboard=[
                    [InlineKeyboardButton(text="✅ Получил", callback_data=f"got:{o.get('oid')}"),
                     InlineKeyboardButton(text="⭐ Оставить отзыв", callback_data=f"rvq:{o.get('oid')}")]])
                await bot.send_message(int(uid),
                    f"🎉 Заказ №{o.get('oid')} приехал! Забрал?", reply_markup=kb)
            else:
                await bot.send_message(int(uid),
                    f"📦 Заказ №{o.get('oid')}: статус обновлён → {STATUS_ICONS[new]} {new}")
            notified += 1
        except Exception:
            pass
    try:
        await c.message.edit_text(
            f"✅ {len(sel)} заказов → {STATUS_ICONS[new]} {new}\nУведомлений отправлено: {notified}" +
            ("" if ok else "\n⚠️ Ошибка GitHub — статусы сохранены локально"))
    except Exception:
        pass
    await c.answer("Готово ✅")


@dp.callback_query(F.data == "mass:no")
async def mass_no(c: types.CallbackQuery):
    try:
        await c.message.edit_text("❌ Отменено — статусы не менял.")
    except Exception:
        pass
    await c.answer()


@dp.callback_query(F.data == "ordclr")
async def ords_clear_ask(c: types.CallbackQuery):
    if not orders:
        return await c.answer("Заказов нет", show_alert=True)
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=f"✅ Да, удалить все {len(orders)}", callback_data="ordclr:yes")],
        [InlineKeyboardButton(text="❌ Отмена", callback_data="ordclr:no")]])
    await c.message.answer(
        f"⚠️ Точно удалить ВСЕ заказы ({len(orders)} шт)?\n"
        "Вместе с ними обнулятся выручка, топы и статистика — обратно не вернуть.",
        reply_markup=kb)
    await c.answer()


@dp.callback_query(F.data.startswith("ordclr:"))
async def ords_clear_go(c: types.CallbackQuery):
    act = c.data.split(":", 1)[1]
    if act != "yes":
        try:
            await c.message.edit_text("❌ Отменено — заказы на месте.")
        except Exception:
            pass
        return await c.answer()
    n = len(orders)
    orders.clear()
    save_json(ORDERS_FILE, orders)
    ok = await push_orders()
    try:
        await c.message.edit_text(f"🗑 Удалено заказов: {n}" +
                                  ("" if ok else "\n⚠️ Ошибка GitHub — удалено локально"))
    except Exception:
        pass
    await c.answer("Удалено")


@dp.callback_query(F.data.startswith("ordset:"))
async def ords_set(c: types.CallbackQuery):
    _, i, n = c.data.split(":")
    i, n = int(i), int(n)
    if not (0 <= i < len(orders)):
        return await c.answer("Заказ не найден", show_alert=True)
    o = orders[i]
    oid = o.get("oid", "#" + str(i + 1))
    new = STATUSES[n]
    old = o.get("status", "новый")
    if old != new:
        o["status"] = new
        if new == "выполнен":
            o["done_ts"] = time.strftime("%Y-%m-%d %H:%M")
        save_json(ORDERS_FILE, orders)
        ok = await push_orders()
        uid = o.get("user_id")
        if uid:
            try:
                if new == "выполнен":
                    kb = InlineKeyboardMarkup(inline_keyboard=[
                        [InlineKeyboardButton(text="✅ Получил", callback_data=f"got:{oid}"),
                         InlineKeyboardButton(text="⭐ Оставить отзыв", callback_data=f"rvq:{oid}")]])
                    await bot.send_message(uid,
                        f"🎉 Заказ {oid} приехал! Забрал?",
                        reply_markup=kb)
                else:
                    await bot.send_message(uid,
                        f"📦 Заказ {oid}: статус обновлён → {STATUS_ICONS[new]} {new}")
            except Exception:
                pass
        await c.message.edit_text(
            f"✅ Заказ {oid}: {old} → {STATUS_ICONS[new]} {new}" +
            ("\n(уведомление клиенту отправлено)" if uid else "") +
            ("" if ok else "\n⚠️ Ошибка GitHub — статус сохранён локально"))
    else:
        await c.message.edit_text(f"ℹ️ Заказ {oid} уже в статусе {new}")
    await c.answer()


@dp.callback_query(F.data == "add")
async def add_start(c: types.CallbackQuery, state: FSMContext):
    await state.set_state(AddProduct.street)
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=f"📍 {s}", callback_data="pickstreet:" + s)]
        for s in street_names()])
    await c.message.answer("📍 На какой точке товар?", reply_markup=kb)
    await c.answer()


@dp.callback_query(AddProduct.street, F.data.startswith("pickstreet:"))
async def add_street_picked(c: types.CallbackQuery, state: FSMContext):
    await state.update_data(street=c.data.split(":", 1)[1])
    await state.set_state(AddProduct.photo)
    await c.message.answer("📷 Пришли фото товара:")
    await c.answer()


@dp.message(AddProduct.photo, F.photo)
async def add_photo(m: types.Message, state: FSMContext):
    await state.update_data(photo=m.photo[-1].file_id)
    await state.set_state(AddProduct.name)
    await m.answer("✏️ Название товара:")


@dp.message(AddProduct.photo)
async def add_photo_err(m: types.Message):
    await m.answer("Нужно фото! Нажми скрепку и пришли картинку.")


@dp.message(AddProduct.name)
async def add_name(m: types.Message, state: FSMContext):
    await state.update_data(name=m.text.strip())
    await state.set_state(AddProduct.price)
    await m.answer("💰 Цена (только число, например 500):")


@dp.message(AddProduct.price)
async def add_price(m: types.Message, state: FSMContext):
    try:
        price = int(m.text.strip().replace(" ", ""))
    except ValueError:
        return await m.answer("Это не число. Введи цену цифрами:")
    await state.update_data(price=price)
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="💧 Жижки", callback_data="setcat:💧 Жижки"),
         InlineKeyboardButton(text="💨 Подики", callback_data="setcat:💨 Подики")],
        [InlineKeyboardButton(text="🧰 Расходники", callback_data="setcat:🧰 Расходники"),
         InlineKeyboardButton(text="🍬 Шайбы", callback_data="setcat:🍬 Шайбы")]])
    await m.answer("Категория:", reply_markup=kb)


@dp.callback_query(AddProduct.price, F.data.startswith("setcat:"))
async def add_flavors(c: types.CallbackQuery, state: FSMContext):
    await state.update_data(cat=c.data.split(":", 1)[1])
    await state.set_state(AddProduct.flavors)
    await c.message.answer("🎯 Вкусы через запятую (например: Манго, Лёд)\n"
                           "или напиши «предзаказ» — вкус станет «Предзаказ 4–5 дней»,\n"
                           "или «-», если товар без вкусов.")
    await c.answer()


@dp.message(AddProduct.flavors)
async def add_flavors_input(m: types.Message, state: FSMContext):
    if m.text.strip() in ("-", "—", "нет"):
        await state.update_data(flavors=[])
        await state.set_state(AddProduct.stock)
        return await m.answer("🔢 Сколько штук в наличии? Одно число (например 5):")
    parts = [p.strip() for p in m.text.replace(";", ",").split(",") if p.strip()]
    if any(p.lower() == "предзаказ" for p in parts):
        fl = ["Предзаказ 4–5 дней"]
    else:
        fl = []
        for p in parts:
            if p not in fl:
                fl.append(p)
    if not fl:
        return await m.answer("Не понял. Вкусы через запятую, «предзаказ» или «-» без вкусов.")
    await state.update_data(flavors=fl)
    await state.set_state(AddProduct.stock)
    if fl == ["Предзаказ 4–5 дней"]:
        await m.answer("🔢 Предзаказ: количество можно поставить 0 —\n"
                       "заказывать такой товар всё равно можно, он приедет через 4–5 дней.\n"
                       "Введи число (например 0 или 10):")
    else:
        await m.answer("🔢 Сколько каждого вкуса на этой точке?\n"
                       "Одно число (например 3)\nили по-отдельности: Манго=2, Лёд=4")


@dp.message(AddProduct.stock)
async def add_stock(m: types.Message, state: FSMContext):
    data = await state.get_data()
    fls = data.get("flavors", [])
    txt = m.text.strip().replace(" ", "")
    result = []
    try:
        if fls and "=" in txt:
            for part in txt.split(","):
                name, q = part.split("=", 1)
                q = int(q)
                for f in fls:
                    if f.lower() == name.lower().strip():
                        result.append({"name": f, "qty": q})
            for f in fls:
                if not any(r["name"] == f for r in result):
                    result.append({"name": f, "qty": 0})
            if not result:
                return await m.answer("Ни один вкус не совпал. Пример: Манго=2, Лёд=4")
        elif fls:
            q = int(txt)
            result = [{"name": f, "qty": q} for f in fls]
        elif not fls:
            q = int(txt)
            result = []
    except (ValueError, IndexError):
        return await m.answer("Не понял число. Например: 3 или Манго=2, Лёд=4")

    await state.clear()
    street = data.get("street", "—")
    code = "p" + str(int(time.time() * 1000))
    photo_bytes = await download_photo(data["photo"])
    ok_img = await gh_upload(f"images/{code}.jpg", photo_bytes)
    flavors = [{"name": r["name"], "stock": {street: r["qty"]}} for r in result]
    products.append({"code": code, "name": data["name"], "price": data["price"],
                     "cat": data.get("cat", "—"), "street": street,
                     "streets": [street], "flavors": flavors,
                     "img": f"{PAGES_BASE}/images/{code}.jpg"})
    save_json(PRODUCTS_FILE, products)
    ok_json = await push_products()
    fl_txt = "; ".join(f"{r['name']} ×{r['qty']} на «{street}»" for r in result) or "без вкусов"
    if ok_img and ok_json:
        await m.answer(f"✅ «{data['name']}» добавлен на «{street}»!\n🎯 Вкусы: {fl_txt}\n"
                       f"На сайте появится через 1–2 минуты.")
    else:
        await m.answer("❌ Ошибка GitHub. Проверь переменную GITHUB_TOKEN в настройках.")


@dp.callback_query(F.data == "restock")
async def restock_start(c: types.CallbackQuery, state: FSMContext):
    await c.answer()
    if not products:
        return await c.message.answer("Нет товаров — добавь через «➕ Добавить товар».")
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=f"💊 {p['name']}", callback_data="rst:" + p["code"])]
        for p in products])
    await c.message.answer("Какой товар пополняем?", reply_markup=kb)


@dp.callback_query(F.data.startswith("rst:"))
async def restock_street(c: types.CallbackQuery, state: FSMContext):
    code = c.data.split(":", 1)[1]
    p = next((x for x in products if x.get("code") == code), None)
    if not p:
        return await c.answer("Товар не найден", show_alert=True)
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=f"📍 {st}", callback_data=f"rstst:{code}:{i}")]
        for i, st in enumerate(p.get("streets", []) or ["—"])])
    await c.message.answer(f"На какой точке пополняем «{p['name']}»?", reply_markup=kb)
    await c.answer()


@dp.callback_query(F.data.startswith("rstst:"))
async def restock_flavor(c: types.CallbackQuery, state: FSMContext):
    _, code, sidx = c.data.split(":")
    p = next((x for x in products if x.get("code") == code), None)
    if not p:
        return await c.answer("Товар не найден", show_alert=True)
    sts = p.get("streets", []) or ["—"]
    st = sts[int(sidx)] if int(sidx) < len(sts) else "—"
    await state.update_data(code=code, street=st)
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=f"{f['name']} ({fl_stock(f, st)} шт)",
                              callback_data=f"rstf:{code}:{int(sidx)}:{i}")]
        for i, f in enumerate(p.get("flavors", []))])
    if not kb.inline_keyboard:
        await state.clear()
        return await c.message.answer(f"У «{p['name']}» нет вкусов — пополнять нечего.")
    await c.message.answer(f"Какой вкус пополняем на «{st}»?", reply_markup=kb)
    await c.answer()


@dp.callback_query(F.data.startswith("rstf:"))
async def restock_qty_ask(c: types.CallbackQuery, state: FSMContext):
    _, code, sidx, fidx = c.data.split(":")
    await state.update_data(code=code, sidx=int(sidx), fidx=int(fidx))
    await state.set_state(Restock.qty)
    await c.message.answer("На сколько штук пополняем? Например: 5")
    await c.answer()


@dp.message(Restock.qty)
async def restock_qty(m: types.Message, state: FSMContext):
    try:
        n = int(m.text.strip().replace(" ", ""))
    except ValueError:
        return await m.answer("Это не число. Введи количество цифрами:")
    data = await state.get_data()
    p = next((x for x in products if x.get("code") == data["code"]), None)
    if p and p.get("flavors"):
        f = p["flavors"][data["fidx"]]
        f.setdefault("stock", {})
        st = data.get("street", "—")
        f["stock"][st] = fl_stock(f, st) + n
        save_json(PRODUCTS_FILE, products)
        ok = await push_products()
        if f["stock"][st] > 0:
            await notify_restock(p["code"], f["name"], p["name"], st)
        await m.answer(f"✅ «{f['name']}» у «{p['name']}» на «{st}»: теперь {f['stock'][st]} шт"
                       + ("." if ok else "\n(локально; ошибка GitHub)"))
    await state.clear()


@dp.callback_query(F.data == "addst")
async def addstreet_start(c: types.CallbackQuery, state: FSMContext):
    await state.set_state(AddStreet.name)
    await c.message.answer("📍 Название улицы (например: Российская):")
    await c.answer()


@dp.message(AddStreet.name)
async def addstreet_name(m: types.Message, state: FSMContext):
    await state.update_data(name=m.text.strip())
    await state.set_state(AddStreet.delivery)
    await m.answer("🚚 Цены доставки: мин и макс через пробел.\n"
                   "Например: 10 100\nБесплатная доставка: 0 0")


@dp.message(AddStreet.delivery)
async def addstreet_finish(m: types.Message, state: FSMContext):
    parts = m.text.strip().replace("₽", "").split()
    try:
        mn, mx = int(parts[0]), int(parts[1])
    except (ValueError, IndexError):
        return await m.answer("Нужно два числа через пробел, например: 10 100")
    data = await state.get_data()
    name = data["name"]
    if not any(s["name"] == name for s in streets):
        streets.append({"name": name, "min": mn, "max": mx})
        save_json(STREETS_FILE, streets)
        ok = await push_streets()
        await m.answer(f"✅ Улица «{name}»: " + ("бесплатно" if mn == 0 and mx == 0
                       else f"доставка {mn}–{mx} ₽")
                       + ("!" if ok else "\n(локально; ошибка GitHub)"))
    else:
        await m.answer("Такая улица уже есть.")
    await state.clear()


@dp.callback_query(F.data == "prolist")
async def prolist(c: types.CallbackQuery):
    await c.answer()
    if not products:
        return await c.message.answer("Товаров пока нет.")
    lines = []
    for p in products:
        s = f"• {p['name']} — {p['price']} ₽ ({p.get('cat', '—')}, 📍 {', '.join(p.get('streets', []) or ['—'])})"
        if p.get("flavors"):
            fl = []
            for f in p["flavors"]:
                per = ", ".join(f"{st} ×{fl_stock(f, st)}"
                                for st in p.get("streets", []) if fl_stock(f, st) > 0)
                if is_preorder(f["name"]):
                    fl.append(f"{f['name']}: ⏳ под заказ (4–5 дней)")
                else:
                    fl.append(f"{f['name']}: {per or 'нет'}")
            s += "\n   🎯 " + "; ".join(fl)
        lines.append(s)
    await c.message.answer(f"📦 Всего товаров: {len(products)}\n\n" + "\n".join(lines))


@dp.callback_query(F.data == "dellist")
async def dellist(c: types.CallbackQuery):
    await c.answer()
    if not products:
        return await c.message.answer("Товаров нет.")
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=f"🗑 {p['name']}", callback_data="del:" + p["code"])]
        for p in products])
    await c.message.answer("Что удалить?", reply_markup=kb)


@dp.callback_query(F.data.startswith("del:"))
async def del_one(c: types.CallbackQuery):
    code = c.data.split(":", 1)[1]
    products[:] = [p for p in products if p["code"] != code]
    save_json(PRODUCTS_FILE, products)
    ok = await push_products()
    await c.message.edit_text("✅ Удалено! Сайт обновится через 1–2 минуты." if ok else "❌ Ошибка GitHub.")


@dp.callback_query(F.data == "stats")
async def stats_cb(c: types.CallbackQuery):
    await c.answer()
    await c.message.answer(build_stats())


def build_stats():
    if not orders:
        return "📊 Заказов пока нет — статистика появится после первых продаж."
    rev = sum(o.get("total", 0) for o in orders)
    dev = sum(o.get("delivery", 0) for o in orders)
    pick = sum(1 for o in orders if str(o.get("type", "")).startswith("самовывоз"))
    by_status = {}
    for o in orders:
        s = o.get("status", "новый")
        by_status[s] = by_status.get(s, 0) + 1
    st_line = " · ".join(f"{STATUS_ICONS.get(s, '')}{s}: {n}" for s, n in by_status.items())
    by_prod, by_flavor = {}, {}
    for o in orders:
        for it in o.get("items", []):
            p = by_prod.setdefault(it["name"], {"qty": 0, "sum": 0})
            p["qty"] += it.get("qty", 1)
            p["sum"] += it.get("qty", 1) * it.get("price", 0)
            if it.get("flavor"):
                key = f"{it['name']} · {it['flavor']}"
                by_flavor[key] = by_flavor.get(key, 0) + it.get("qty", 1)
    top = "\n".join(f"{i + 1}. {k} — {v['qty']} шт, {v['sum']} ₽"
                    for i, (k, v) in enumerate(sorted(by_prod.items(),
                                                      key=lambda kv: -kv[1]["qty"])[:5]))
    fl = "\n".join(f"• {k} — {v} шт"
                   for k, v in sorted(by_flavor.items(), key=lambda kv: -kv[1])[:7])
    return (f"📊 Статистика\nЗаказов: {len(orders)}\n{st_line or '—'}\n"
            f"🚚 Доставка: {len(orders) - pick} · 🏠 Самовывоз: {pick}\nВыручка: {rev} ₽ + доставка {dev} ₽\n\n"
            f"🔥 Топ товаров:\n{top or '—'}\n\n🎯 Популярные вкусы:\n{fl or '—'}")


# --- Выручка ---
def build_revenue():
    if not orders:
        return "📈 Заказов пока нет — выручка появится после первых продаж."

    def tot(o):
        return o.get("total", 0) + o.get("delivery", 0)

    def ts_of(o):
        try:
            return time.mktime(time.strptime(o.get("ts", ""), "%Y-%m-%d %H:%M"))
        except Exception:
            return 0

    now = time.time()
    done = [o for o in orders if o.get("status") == "выполнен"]
    active = [o for o in orders if o.get("status") in ("новый", "в сборке", "в пути")]
    cancelled = [o for o in orders if o.get("status") == "отменён"]
    rev_all = sum(tot(o) for o in done)
    rev_day = sum(tot(o) for o in done if now - ts_of(o) < 24 * 3600)
    rev_week = sum(tot(o) for o in done if now - ts_of(o) < 7 * 24 * 3600)
    avg = rev_all // len(done) if done else 0
    return (f"📈 Выручка\n\n"
            f"✅ Получено: {rev_all} ₽ ({len(done)} заказов)\n"
            f"🕒 За 24 часа: {rev_day} ₽ · За 7 дней: {rev_week} ₽\n"
            f"🧮 Средний чек: {avg} ₽\n\n"
            f"🚚 В ожидании: {sum(tot(o) for o in active)} ₽ ({len(active)} заказов)\n"
            f"🚫 Отменено: {len(cancelled)}")


@dp.callback_query(F.data == "rev")
async def rev_cb(c: types.CallbackQuery):
    await c.answer()
    await c.message.answer(build_revenue())


@dp.message(Command("rev"))
async def rev_cmd(m: types.Message):
    if is_admin(m.from_user.id):
        await m.answer(build_revenue())


# --- Кнопки у заказа админа и клиента ---
@dp.callback_query(F.data.startswith("ordacc:"))
async def ord_acc(c: types.CallbackQuery):
    oid = c.data.split(":", 1)[1]
    o = next((x for x in orders if str(x.get("oid")) == oid), None)
    if not o:
        return await c.answer("Заказ не найден", show_alert=True)
    if o.get("status") != "новый":
        return await c.answer(f"Уже «{o.get('status')}»", show_alert=True)
    o["status"] = "в сборке"
    dec_lines = []
    for it in o.get("items", []):
        p = next((x for x in products if x.get("code") == it.get("code")), None)
        if not p:
            continue
        f = next((x for x in p.get("flavors", []) if x.get("name") == (it.get("flavor") or "")), None)
        if not f:
            continue
        if is_preorder(it.get("flavor")):
            dec_lines.append(f"• {p['name']} · {it.get('flavor')} — ⏳ предзаказ, остатки не трогаем")
            continue
        d = f.setdefault("stock", {})
        st = str(it.get("street") or "")
        if st not in d:
            cand = [k for k in d if d.get(k)]
            if not cand:
                continue
            st = cand[0]
        try:
            q = max(0, d.get(st, 0) - int(it.get("qty", 0) or 0))
        except (TypeError, ValueError):
            q = d.get(st, 0)
        was = d.get(st, 0)
        d[st] = q
        mark = ""
        if q == 0:
            mark = " — ❌ закончился"
        elif q <= 2:
            mark = " — ❗ мало осталось"
        dec_lines.append(f"• {p['name']} · {it.get('flavor')} @ {st}: {was} → {q}{mark}")
    if dec_lines:
        save_json(PRODUCTS_FILE, products)
        await push_products()
        for aid in admins:
            try:
                await bot.send_message(aid, "📉 Остатки после заказа №" + oid + ":\n" + "\n".join(dec_lines[:15]))
            except Exception:
                pass
    save_json(ORDERS_FILE, orders)
    await push_orders()
    uid2 = o.get("user_id")
    if uid2:
        try:
            await bot.send_message(uid2, f"📦 Заказ №{oid} принят в работу! Статус: 🧰 в сборке")
        except Exception:
            pass
    try:
        await c.message.edit_text((c.message.text or "") + "\n\n✅ Принято → в сборке")
    except Exception:
        pass
    await c.answer("Принято ✅")


@dp.callback_query(F.data.startswith("ordtel:"))
async def ord_tel(c: types.CallbackQuery):
    oid = c.data.split(":", 1)[1]
    o = next((x for x in orders if str(x.get("oid")) == oid), None)
    if not o:
        return await c.answer("Заказ не найден", show_alert=True)
    await c.answer(f"📞 {o.get('phone', '—')} · {o.get('name', '—')}", show_alert=True)


@dp.callback_query(F.data.startswith("got:"))
async def got_cb(c: types.CallbackQuery):
    oid = c.data.split(":", 1)[1]
    o = next((x for x in orders if str(x.get("oid")) == oid), None)
    if o:
        o["received"] = True
        save_json(ORDERS_FILE, orders)
        await push_orders()
    try:
        await c.message.edit_text("💜 Спасибо, что забрал заказ! Если что-то не так — напиши в поддержку.")
    except Exception:
        pass
    await c.answer()


@dp.callback_query(F.data.startswith("rvq:"))
async def rvq_cb(c: types.CallbackQuery):
    oid = c.data.split(":", 1)[1]
    o = next((x for x in orders if str(x.get("oid")) == oid), None)
    if not o:
        return await c.answer("Заказ не найден", show_alert=True)
    await review_ask(o.get("user_id"), o)
    await c.answer("Оцени от 1 до 5 ниже ⭐")


# --- Отзывы ---
async def review_ask(uid, o):
    oid = o.get("oid", "?")
    names = ", ".join(i.get("name", "") for i in o.get("items", [])[:3]) or "твой заказ"
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="⭐" * n, callback_data=f"rate:{oid}:{n}")]
        for n in range(1, 6)])
    try:
        await bot.send_message(uid,
            f"💬 Заказ №{oid} ({names}) уже у тебя!\nПонравился товар? Оцени от 1 до 5:",
            reply_markup=kb)
    except Exception:
        pass


@dp.callback_query(F.data.startswith("rate:"))
async def rate_cb(c: types.CallbackQuery):
    _, oid, n = c.data.split(":")
    n = int(n)
    o = next((x for x in orders if str(x.get("oid")) == oid), None)
    if not o:
        return await c.answer("Заказ не найден", show_alert=True)
    reviews[oid] = {"user_id": o.get("user_id"), "rating": n,
                    "items": o.get("items", []), "ts": time.strftime("%Y-%m-%d %H:%M")}
    o["review"] = n
    author = (o.get("name") or "клиент")
    ts_now = time.strftime("%Y-%m-%d %H:%M")
    for it in o.get("items", []):
        pcode = it.get("code")
        if not pcode:
            continue
        reviews.setdefault(pcode, [])
        if not any(isinstance(x, dict) and x.get("oid") == oid for x in reviews[pcode]):
            reviews[pcode].append({"stars": n, "text": "Оценка из чата",
                                   "author": author, "oid": oid, "ts": ts_now})
    save_json(REVIEWS_FILE, reviews)
    await push_reviews()
    save_json(ORDERS_FILE, orders)
    await push_orders()
    try:
        await c.message.edit_text(f"💛 Спасибо! Оценка ⭐{n} сохранена — увидим её на сайте.")
    except Exception:
        pass
    await c.answer()


async def review_tick():
    while True:
        try:
            now = time.time()
            for o in list(orders):
                if o.get("status") != "выполнен" or o.get("review_sent"):
                    continue
                ts = o.get("done_ts")
                if not ts:
                    continue
                try:
                    t0 = time.mktime(time.strptime(ts, "%Y-%m-%d %H:%M"))
                except Exception:
                    continue
                if now - t0 >= 24 * 3600:
                    o["review_sent"] = True
                    save_json(ORDERS_FILE, orders)
                    await push_orders()
                    await review_ask(int(o.get("user_id")), o)
        except Exception as e:
            logging.error(f"review tick: {e}")
        await asyncio.sleep(1800)


async def main():
    global session
    logging.basicConfig(level=logging.INFO)
    if not TOKEN:
        logging.error("Не задана переменная окружения BOT_TOKEN! Добавь её в настройках хостинга.")
        sys.exit(1)
    if not GITHUB_TOKEN:
        logging.error("Не задана переменная окружения GITHUB_TOKEN! Добавь её в настройках хостинга.")
        sys.exit(1)
    while True:
        session = aiohttp.ClientSession()
        asyncio.create_task(review_tick())
        try:
            await dp.start_polling(bot)
        except Exception as e:
            logging.error("Сбой: %s — перезапуск через 10 сек", e)
        try:
            await session.close()
        except Exception:
            pass
        await asyncio.sleep(10)


if __name__ == "__main__":
    asyncio.run(main())
