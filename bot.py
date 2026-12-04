import asyncio, html, json, logging, os, random, re, tempfile, time
from pathlib import Path
from aiogram import Bot, Dispatcher, F
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command
from aiogram.types import Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton
from aiogram.utils.keyboard import InlineKeyboardBuilder

import db
from parsers import parse_file, ParseError, SUPPORTED

TOKEN = os.getenv("BOT_TOKEN", "BU_YERGA_TOKEN_QOYING")
# Admin Telegram ID lari: ADMIN_IDS="123456789,987654321" yoki shu yerga yozing.
# ID ni bilish uchun botga /myid yuboring.
ADMIN_IDS = {int(x) for x in os.getenv("ADMIN_IDS", "").replace(" ", "").split(",") if x}
TESTS_DIR = Path(__file__).parent / "tests"

# --- Premium sozlamalari (muhit o'zgaruvchilari orqali o'zgartiriladi) ---
FREE_QUESTIONS = int(os.getenv("FREE_QUESTIONS", "10"))        # bepul: har testdan nechta savol
FREE_DAILY_STARTS = int(os.getenv("FREE_DAILY_STARTS", "3"))   # bepul: kuniga nechta test
PRICE_TEXT = os.getenv("PRICE_TEXT", "30 kun — 30 000 so'm\n90 kun — 80 000 so'm")
PAY_INFO = os.getenv("PAY_INFO", "Karta: 0000 0000 0000 0000 (Ism Familiya)")
AWAITING: set[int] = set()   # chek yuborishi kutilayotgan foydalanuvchilar
LETTERS = "ABCDEFGHIJ"

dp = Dispatcher()
TESTS: list[dict] = []          # {"title", "file", "questions"}
SESSIONS: dict[int, dict] = {}

HELP = (
    "<b>Qo'llab-quvvatlanadigan fayllar:</b> .txt, .docx, .xml, .xlsx, .json, .mtx/.mxl (faqat ochiq XML bo'lsa)\n\n"
    "<b>TXT / Word formati</b> (har savol ketma-ket, bo'sh qator shart emas):\n"
    "<code>1. Yerning yo'ldoshi qaysi?\n-Mars\n+Oy\n-Venera</code>\n"
    "<code>+</code> yoki <code>*</code> to'g'ri javob, <code>-</code> noto'g'ri. Bir nechta <code>+</code> bo'lsa, ko'p javobli savol.\n\n"
    "Yoki harfli ko'rinishda:\n"
    "<code>2+2 nechta?\nA) 3\nB) 4\nC) 5\nJavob: B</code>\n\n"
    "<b>Word jadvali:</b> Savol | A | B | C | D | To'g'ri (masalan B yoki A,C)\n"
    "<b>XML:</b> &lt;question text=\"..\"&gt;&lt;option correct=\"1\"&gt;..&lt;/option&gt;&lt;/question&gt;"
)


# ---------- Saqlash / yuklash ----------
def load_all():
    TESTS.clear()
    TESTS_DIR.mkdir(exist_ok=True)
    for p in sorted(TESTS_DIR.glob("*.json")):
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
            if d["questions"]:
                TESTS.append({"title": d["title"], "file": p.name, "questions": d["questions"]})
        except Exception as e:
            logging.warning("O'qib bo'lmadi %s: %s", p.name, e)


def save_test(stem: str, parsed: dict) -> tuple[str, bool]:
    safe = re.sub(r"[^\w\-. ]", "_", stem, flags=re.U).strip()[:60] or "test"
    path = TESTS_DIR / f"{safe}.json"
    existed = path.exists()
    path.write_text(json.dumps({"title": parsed["title"], "questions": parsed["questions"]},
                               ensure_ascii=False, indent=1), encoding="utf-8")
    return path.name, existed


def is_admin(uid: int) -> bool:
    return uid in ADMIN_IDS


async def safe_edit(msg: Message, text: str, kb=None):
    try:
        await msg.edit_text(text, reply_markup=kb, parse_mode="HTML")
    except TelegramBadRequest:
        pass


# ---------- Premium yordamchilari ----------
def is_prem(uid: int) -> bool:
    return is_admin(uid) or db.is_premium(uid)


def fmt_date(ts: int) -> str:
    return time.strftime("%d.%m.%Y", time.localtime(ts))


def status_line(uid: int) -> str:
    if is_admin(uid):
        return "👑 Siz adminsiz (cheksiz premium)"
    until = db.premium_until(uid)
    if until > time.time():
        return f"👑 Premium: {fmt_date(until)} gacha"
    left = max(0, FREE_DAILY_STARTS - db.starts_today(uid))
    return f"🆓 Bepul tarif: bugun yana {left} ta test, har testdan {FREE_QUESTIONS} ta savol"


def premium_text(uid: int) -> str:
    return (f"{status_line(uid)}\n\n"
            "<b>👑 Premium imkoniyatlari</b>\n"
            "• Barcha savollar, cheksiz urinishlar\n"
            "• Savol va variantlar har safar aralashtiriladi\n"
            "• Test oxirida xatolar tahlili\n"
            "• Natijalar tarixi (/profile)\n\n"
            f"<b>Narxlar:</b>\n{html.escape(PRICE_TEXT)}")


def premium_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="💳 Premium olish", callback_data="buy")]])


# ---------- Foydalanuvchi qismi ----------
def tests_kb() -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    for i, t in enumerate(TESTS):
        b.button(text=f"{t['title']} ({len(t['questions'])})"[:60], callback_data=f"t:{i}")
    b.adjust(1)
    return b.as_markup()


def build_questions(test: dict, premium: bool) -> list[dict]:
    qs = [dict(q) for q in test["questions"]]
    if not premium:
        return qs[:FREE_QUESTIONS]
    random.shuffle(qs)
    for q in qs:
        order = list(range(len(q["options"])))
        random.shuffle(order)
        q["options"] = [q["options"][i] for i in order]
        q["correct"] = sorted(order.index(c) for c in q["correct"])
    return qs


def question_text(s: dict) -> str:
    q = s["qs"][s["i"]]
    lines = [f"<b>Savol {s['i']+1}/{len(s['qs'])}</b>", html.escape(q["q"]), ""]
    for k, o in enumerate(q["options"]):
        mark = "✅ " if k in s["sel"] else ""
        lines.append(f"{mark}<b>{LETTERS[k]}.</b> {html.escape(o)}")
    if len(q["correct"]) > 1:
        lines += ["", "<i>Bir nechta javob tanlang, so'ng «Tasdiqlash» bosing.</i>"]
    return "\n".join(lines)


def question_kb(s: dict) -> InlineKeyboardMarkup:
    q = s["qs"][s["i"]]
    b = InlineKeyboardBuilder()
    for k in range(len(q["options"])):
        b.button(text=LETTERS[k], callback_data=f"a:{k}")
    b.adjust(5)
    if len(q["correct"]) > 1:
        b.row(InlineKeyboardButton(text="Tasdiqlash ✔️", callback_data="ok"))
    return b.as_markup()


async def send_question(msg: Message, s: dict):
    await msg.answer(question_text(s), reply_markup=question_kb(s), parse_mode="HTML")


def review_chunks(wrong: list[dict]) -> list[str]:
    chunks, cur = [], "<b>📝 Xatolar tahlili</b>\n"
    for q in wrong:
        right = "; ".join(f"{LETTERS[k]}) {q['options'][k]}" for k in q["correct"])
        item = f"\n❌ {html.escape(q['q'])}\n✅ <b>{html.escape(right)}</b>\n"
        if len(cur) + len(item) > 3800:
            chunks.append(cur)
            cur = ""
        cur += item
    chunks.append(cur)
    return chunks


async def finish(msg: Message, uid: int):
    s = SESSIONS.pop(uid)
    n = len(s["qs"])
    pct = round(s["score"] / n * 100)
    db.add_result(uid, s["title"], s["score"], n)
    await msg.answer(f"🏁 <b>Test tugadi</b>\nTo'g'ri: {s['score']}/{n} ({pct}%)", parse_mode="HTML")
    if s["premium"]:
        if s["wrong"]:
            for ch in review_chunks(s["wrong"]):
                await msg.answer(ch, parse_mode="HTML")
    else:
        extra = ""
        if s["total"] > n:
            extra += f"Bu testda {s['total']} ta savol bor, siz {n} tasini yechdingiz.\n"
        if s["wrong"]:
            extra += f"Sizda {len(s['wrong'])} ta xato bor. Xatolar tahlili faqat Premiumda.\n"
        if extra:
            await msg.answer("🔒 " + extra + "\n/premium", parse_mode="HTML")
    await msg.answer("Yangi test uchun /start")


async def check(cb: CallbackQuery, s: dict):
    q = s["qs"][s["i"]]
    ok = sorted(s["sel"]) == q["correct"]
    s["score"] += ok
    if not ok:
        s["wrong"].append(q)
    right = ", ".join(LETTERS[k] for k in q["correct"])
    await safe_edit(cb.message, question_text(s) + f"\n\n{'✅ To‘g‘ri' if ok else '❌ Noto‘g‘ri'}. Javob: <b>{right}</b>")
    s["i"] += 1
    s["sel"] = set()
    if s["i"] >= len(s["qs"]):
        await finish(cb.message, cb.from_user.id)
    else:
        await send_question(cb.message, s)


@dp.message(Command("start"))
async def start(m: Message):
    u = m.from_user
    db.upsert_user(u.id, u.full_name, u.username)
    SESSIONS.pop(u.id, None)
    if not TESTS:
        return await m.answer("Hozircha testlar yo'q.")
    await m.answer(f"{status_line(u.id)}\n\nTestni tanlang:", reply_markup=tests_kb())


@dp.message(Command("myid"))
async def myid(m: Message):
    await m.answer(f"Sizning ID: <code>{m.from_user.id}</code>", parse_mode="HTML")


@dp.message(Command("premium"))
async def premium_cmd(m: Message):
    await m.answer(premium_text(m.from_user.id), reply_markup=premium_kb(), parse_mode="HTML")


@dp.message(Command("profile"))
async def profile(m: Message):
    uid = m.from_user.id
    text = status_line(uid)
    if is_prem(uid):
        rows = db.last_results(uid, 10)
        if rows:
            text += "\n\n<b>So'nggi natijalar:</b>\n" + "\n".join(
                f"• {html.escape(r['title'])}: {r['score']}/{r['total']} ({fmt_date(r['ts'])})" for r in rows)
        await m.answer(text, parse_mode="HTML")
    else:
        await m.answer(text + "\n\n🔒 Natijalar tarixi faqat Premiumda: /premium", parse_mode="HTML")


@dp.callback_query(F.data.startswith("t:"))
async def pick_test(cb: CallbackQuery):
    uid = cb.from_user.id
    idx = int(cb.data[2:])
    if idx >= len(TESTS):
        return await cb.answer("Test topilmadi, /start bosing", show_alert=True)
    prem = is_prem(uid)
    if not prem and db.starts_today(uid) >= FREE_DAILY_STARTS:
        await cb.answer()
        return await cb.message.answer(
            f"🔒 Bepul tarifda kuniga {FREE_DAILY_STARTS} ta test. Bugungi limit tugadi.\n\n" + premium_text(uid),
            reply_markup=premium_kb(), parse_mode="HTML")
    test = TESTS[idx]
    db.add_start(uid) if not prem else None
    s = SESSIONS[uid] = {"qs": build_questions(test, prem), "title": test["title"], "total": len(test["questions"]),
                         "i": 0, "score": 0, "sel": set(), "wrong": [], "premium": prem}
    await cb.answer()
    await send_question(cb.message, s)


@dp.callback_query(F.data.startswith("a:"))
async def answer(cb: CallbackQuery):
    s = SESSIONS.get(cb.from_user.id)
    if not s:
        return await cb.answer("/start bosing", show_alert=True)
    k = int(cb.data[2:])
    q = s["qs"][s["i"]]
    await cb.answer()
    if len(q["correct"]) > 1:
        s["sel"] ^= {k}
        await safe_edit(cb.message, question_text(s), question_kb(s))
    else:
        s["sel"] = {k}
        await check(cb, s)


@dp.callback_query(F.data == "ok")
async def confirm(cb: CallbackQuery):
    s = SESSIONS.get(cb.from_user.id)
    if not s or not s["sel"]:
        return await cb.answer("Avval javob tanlang", show_alert=True)
    await cb.answer()
    await check(cb, s)


# ---------- To'lov (chek yuborish) ----------
@dp.callback_query(F.data == "buy")
async def buy(cb: CallbackQuery):
    await cb.answer()
    if not ADMIN_IDS:
        return await cb.message.answer("To'lovni qabul qilish hozircha sozlanmagan.")
    AWAITING.add(cb.from_user.id)
    await cb.message.answer(
        f"💳 <b>To'lov</b>\n{html.escape(PRICE_TEXT)}\n\n{html.escape(PAY_INFO)}\n\n"
        "To'lovdan keyin <b>chek rasmini (skrinshotni)</b> shu chatga yuboring. Admin tasdiqlagach premium yoqiladi.",
        parse_mode="HTML")


async def forward_receipt(m: Message, bot: Bot):
    u = m.from_user
    AWAITING.discard(u.id)
    db.upsert_user(u.id, u.full_name, u.username)
    cap = f"💳 Chek: {u.full_name} (@{u.username or '-'}) ID {u.id}"
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✅ 30 kun", callback_data=f"pay:{u.id}:30"),
         InlineKeyboardButton(text="✅ 90 kun", callback_data=f"pay:{u.id}:90")],
        [InlineKeyboardButton(text="❌ Rad etish", callback_data=f"payno:{u.id}")]])
    sent = 0
    for a in ADMIN_IDS:
        try:
            await bot.copy_message(a, m.chat.id, m.message_id, caption=cap, reply_markup=kb)
            sent += 1
        except Exception as e:
            logging.warning("Adminga yuborilmadi %s: %s", a, e)
    await m.answer("✅ Chek adminga yuborildi. Tasdiqlanishini kuting." if sent else "Xatolik: admin bilan bog'lanib bo'lmadi.")


@dp.callback_query(F.data.startswith("pay:"))
async def pay_ok(cb: CallbackQuery):
    if not is_admin(cb.from_user.id):
        return await cb.answer("Ruxsat yo'q", show_alert=True)
    _, uid, days = cb.data.split(":")
    until = db.grant(int(uid), int(days))
    await cb.answer("Premium berildi")
    try:
        await cb.message.edit_reply_markup(reply_markup=None)
    except TelegramBadRequest:
        pass
    await cb.message.answer(f"✅ {uid} ga {days} kun premium berildi ({fmt_date(until)} gacha). — {cb.from_user.full_name}")
    try:
        await cb.bot.send_message(int(uid), f"🎉 Premium yoqildi: {fmt_date(until)} gacha. /start")
    except Exception:
        pass


@dp.callback_query(F.data.startswith("payno:"))
async def pay_no(cb: CallbackQuery):
    if not is_admin(cb.from_user.id):
        return await cb.answer("Ruxsat yo'q", show_alert=True)
    uid = int(cb.data.split(":")[1])
    await cb.answer("Rad etildi")
    try:
        await cb.message.edit_reply_markup(reply_markup=None)
    except TelegramBadRequest:
        pass
    await cb.message.answer(f"❌ {uid} ning cheki rad etildi. — {cb.from_user.full_name}")
    try:
        await cb.bot.send_message(uid, "❌ To'lov tasdiqlanmadi. Muammo bo'lsa admin bilan bog'laning.")
    except Exception:
        pass


# ---------- Admin panel ----------
def panel_kb() -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.button(text="📋 Testlar / 🗑 O'chirish", callback_data="adm:list")
    b.button(text="📊 Statistika", callback_data="adm:stats")
    b.button(text="👑 Premium foydalanuvchilar", callback_data="adm:prem")
    b.button(text="ℹ️ Fayl formatlari va buyruqlar", callback_data="adm:help")
    b.adjust(1)
    return b.as_markup()


PANEL_TEXT = ("⚙️ <b>Admin panel</b>\n\nTest qo'shish: shu chatga <b>.txt, .docx, .xml</b> (yoki .xlsx, .json, .mtx) "
              "faylni yuboring.\nHozir testlar: <b>{n}</b>")

CMD_HELP = ("\n\n<b>Buyruqlar:</b>\n"
            "<code>/grant ID KUN</code> — premium berish\n"
            "<code>/revoke ID</code> — premiumni olib tashlash\n"
            "<code>/broadcast matn</code> — hammaga xabar")


@dp.message(Command("admin"))
async def admin(m: Message):
    if not is_admin(m.from_user.id):
        return await m.answer(f"Ruxsat yo'q. Sizning ID: <code>{m.from_user.id}</code>\n"
                              "Uni ADMIN_IDS ga qo'shing.", parse_mode="HTML")
    await m.answer(PANEL_TEXT.format(n=len(TESTS)), reply_markup=panel_kb(), parse_mode="HTML")


@dp.message(Command("grant"))
async def grant_cmd(m: Message, bot: Bot):
    if not is_admin(m.from_user.id):
        return
    p = (m.text or "").split()
    if len(p) != 3 or not p[1].isdigit() or not p[2].isdigit():
        return await m.answer("Format: /grant ID KUN")
    until = db.grant(int(p[1]), int(p[2]))
    await m.answer(f"✅ {p[1]} ga premium: {fmt_date(until)} gacha")
    try:
        await bot.send_message(int(p[1]), f"🎉 Premium yoqildi: {fmt_date(until)} gacha. /start")
    except Exception:
        pass


@dp.message(Command("revoke"))
async def revoke_cmd(m: Message):
    if not is_admin(m.from_user.id):
        return
    p = (m.text or "").split()
    if len(p) != 2 or not p[1].isdigit():
        return await m.answer("Format: /revoke ID")
    db.revoke(int(p[1]))
    await m.answer(f"✅ {p[1]} ning premiumi olib tashlandi")


@dp.message(Command("broadcast"))
async def broadcast(m: Message, bot: Bot):
    if not is_admin(m.from_user.id):
        return
    text = (m.text or "").partition(" ")[2].strip()
    if not text:
        return await m.answer("Format: /broadcast xabar matni")
    ok = bad = 0
    for uid in db.all_ids():
        try:
            await bot.send_message(uid, text)
            ok += 1
        except Exception:
            bad += 1
        await asyncio.sleep(0.05)
    await m.answer(f"Yuborildi: {ok}, yetmadi: {bad}")


@dp.callback_query(F.data.startswith("adm:"))
async def adm_menu(cb: CallbackQuery):
    if not is_admin(cb.from_user.id):
        return await cb.answer("Ruxsat yo'q", show_alert=True)
    await cb.answer()
    act = cb.data[4:]
    back = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="⬅️ Orqaga", callback_data="adm:home")]])
    if act == "home":
        await safe_edit(cb.message, PANEL_TEXT.format(n=len(TESTS)), panel_kb())
    elif act == "help":
        await safe_edit(cb.message, HELP + CMD_HELP, back)
    elif act == "stats":
        st = db.stats()
        await safe_edit(cb.message, f"📊 <b>Statistika</b>\nFoydalanuvchilar: {st['users']}\nPremium: {st['premium']}\n"
                        f"Jami yechilgan testlar: {st['results']}\nBugun: {st['today']}", back)
    elif act == "prem":
        rows = db.premium_list()
        body = "\n".join(f"• {html.escape(r['name'] or '-')} (@{r['username'] or '-'}) <code>{r['id']}</code> — {fmt_date(r['premium_until'])}"
                         for r in rows[:40]) or "Hozircha yo'q."
        await safe_edit(cb.message, f"👑 <b>Premium foydalanuvchilar</b> ({len(rows)})\n\n{body}", back)
    elif act == "list":
        if not TESTS:
            return await safe_edit(cb.message, "Testlar yo'q.", back)
        b = InlineKeyboardBuilder()
        for i, t in enumerate(TESTS):
            b.button(text=f"🗑 {t['title']} ({len(t['questions'])})"[:60], callback_data=f"d:{i}")
        b.button(text="⬅️ Orqaga", callback_data="adm:home")
        b.adjust(1)
        await safe_edit(cb.message, "O'chirish uchun testni tanlang:", b.as_markup())


@dp.callback_query(F.data.startswith("d:"))
async def del_ask(cb: CallbackQuery):
    if not is_admin(cb.from_user.id):
        return await cb.answer("Ruxsat yo'q", show_alert=True)
    idx = int(cb.data[2:])
    if idx >= len(TESTS):
        return await cb.answer("Topilmadi", show_alert=True)
    t = TESTS[idx]
    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="Ha, o'chirish", callback_data=f"dy:{idx}"),
        InlineKeyboardButton(text="Bekor qilish", callback_data="adm:list")]])
    await cb.answer()
    await safe_edit(cb.message, f"«{html.escape(t['title'])}» testini o'chiraymi?", kb)


@dp.callback_query(F.data.startswith("dy:"))
async def del_do(cb: CallbackQuery):
    if not is_admin(cb.from_user.id):
        return await cb.answer("Ruxsat yo'q", show_alert=True)
    idx = int(cb.data[3:])
    if idx < len(TESTS):
        path = TESTS_DIR / Path(TESTS[idx]["file"]).name   # papkadan tashqariga chiqmaslik uchun
        if path.suffix == ".json" and path.exists():
            path.unlink()
    load_all()
    await cb.answer("O'chirildi")
    await safe_edit(cb.message, PANEL_TEXT.format(n=len(TESTS)), panel_kb())


async def upload_test(m: Message, bot: Bot):
    name = m.document.file_name or "test"
    ext = Path(name).suffix.lower()
    if ext == ".doc":
        return await m.answer("Eski .doc qo'llab-quvvatlanmaydi. Wordda «Saqlash → .docx» qiling.")
    if ext not in SUPPORTED:
        return await m.answer("Faqat .txt, .docx, .xml, .xlsx, .json, .mtx/.mxl fayl yuboring.")
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp) / Path(name).name
        await bot.download(m.document, destination=tmp_path)
        try:
            parsed = parse_file(tmp_path)
        except ParseError as e:
            return await m.answer(f"❌ {html.escape(str(e))}", parse_mode="HTML")
    if not parsed["questions"]:
        return await m.answer("❌ Fayldan birorta ham savol topilmadi.\n\n" + HELP, parse_mode="HTML")
    fname, existed = save_test(Path(name).stem, parsed)
    load_all()
    txt = f"✅ «{html.escape(parsed['title'])}» {'yangilandi' if existed else 'qo‘shildi'}: {len(parsed['questions'])} ta savol."
    if parsed["skipped"]:
        txt += f"\n⚠️ {parsed['skipped']} ta savol o'tkazib yuborildi (to'g'ri javob belgilanmagan yoki variantlar kam)."
    await m.answer(txt, parse_mode="HTML")


@dp.message(F.document | F.photo)
async def media(m: Message, bot: Bot):
    uid = m.from_user.id
    if is_admin(uid):
        if m.document:
            await upload_test(m, bot)
        return
    if uid in AWAITING:
        return await forward_receipt(m, bot)
    if m.document:
        await m.answer("Fayl yuklashga ruxsat yo'q.")


async def main():
    logging.basicConfig(level=logging.INFO)
    db.init()
    load_all()
    await dp.start_polling(Bot(TOKEN))


if __name__ == "__main__":
    asyncio.run(main())
