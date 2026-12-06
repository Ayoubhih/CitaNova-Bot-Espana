import os
import re
import sqlite3
import logging
import asyncio
from datetime import datetime
from telegram import (
    Update, InlineKeyboardButton, InlineKeyboardMarkup,
)
from telegram.ext import (
    Application, CommandHandler, MessageHandler, CallbackQueryHandler,
    ContextTypes, filters,
)

TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
ADMIN_IDS = {int(x) for x in os.getenv("ADMIN_IDS", "").split(",") if x.strip().isdigit()}
DB_PATH = os.getenv("DATABASE_PATH", "citanova.sqlite3")
OFFICIAL_URL = "https://sede.administracionespublicas.gob.es/pagina/index/directorio/icpplus"

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("citanova")

PROVINCES = [
    "Madrid", "Barcelona", "Valencia", "Sevilla", "Alicante", "Málaga",
    "Murcia", "Cádiz", "Granada", "Zaragoza", "Girona", "Tarragona",
    "Castellón", "Almería", "Córdoba", "Toledo", "Cuenca", "Ciudad Real",
    "Guadalajara", "Salamanca", "Valladolid", "A Coruña", "Pontevedra",
    "Asturias", "Cantabria", "Bizkaia", "Gipuzkoa", "Araba", "Navarra",
    "La Rioja", "Badajoz", "Cáceres", "Huelva", "Jaén", "Huesca", "Teruel",
    "Lleida", "León", "Burgos", "Palencia", "Segovia", "Soria", "Zamora",
    "Ávila", "Ourense", "Lugo", "Las Palmas", "Santa Cruz de Tenerife",
    "Baleares", "Ceuta", "Melilla"
]
PROCEDURES = ["TOMA DE HUELLAS", "Autorización de regreso", "Certificado UE", "Otros trámites"]
OFFICES = ["جميع المكاتب", "مكتب محدد"]
PERIODS = ["أي وقت", "الصباح", "بعد الظهر"]

def db():
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    con.execute("""
    CREATE TABLE IF NOT EXISTS profiles (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      chat_id INTEGER NOT NULL,
      label TEXT NOT NULL,
      service TEXT NOT NULL DEFAULT 'Extranjería',
      province TEXT NOT NULL,
      procedure TEXT NOT NULL,
      office TEXT NOT NULL,
      period TEXT NOT NULL DEFAULT 'أي وقت',
      active INTEGER NOT NULL DEFAULT 1,
      created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    )""")
    con.execute("""CREATE TABLE IF NOT EXISTS notices (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      profile_id INTEGER NOT NULL,
      notice_text TEXT NOT NULL,
      created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    )""")

    # Migrate databases created by the earlier CitaNova version.
    columns = {row[1] for row in con.execute("PRAGMA table_info(profiles)").fetchall()}
    migrations = {
        "service": "TEXT NOT NULL DEFAULT 'Extranjería'",
        "province": "TEXT NOT NULL DEFAULT ''",
        "procedure": "TEXT NOT NULL DEFAULT 'TOMA DE HUELLAS'",
        "office": "TEXT NOT NULL DEFAULT 'جميع المكاتب'",
        "period": "TEXT NOT NULL DEFAULT 'أي وقت'",
        "active": "INTEGER NOT NULL DEFAULT 1",
        "created_at": "TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP",
    }
    for column, definition in migrations.items():
        if column not in columns:
            con.execute(f"ALTER TABLE profiles ADD COLUMN {column} {definition}")

    # Older builds called the province field 'city'. Preserve its values.
    columns = {row[1] for row in con.execute("PRAGMA table_info(profiles)").fetchall()}
    if "city" in columns:
        con.execute("UPDATE profiles SET province=city WHERE province='' OR province IS NULL")
    con.commit()
    return con

def norm(s):
    return re.sub(r"\s+", " ", (s or "").strip()).casefold()

def main_menu():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🔎 بحث عن موعد / إضافة طلب", callback_data="new")],
        [InlineKeyboardButton("📁 ملفاتي وطلباتي", callback_data="list")],
        [InlineKeyboardButton("🌐 فتح الموقع الرسمي", url=OFFICIAL_URL)],
        [InlineKeyboardButton("ℹ️ المساعدة", callback_data="help")],
    ])

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.clear()
    await update.effective_message.reply_text(
        "مرحبا بك في CitaNova España 🇪🇸\n\n"
        "نظام لتنظيم عدة ملفات بحث، كل ملف مرتبط بالمقاطعة والإجراء والمكتب والتفضيلات ديالو.\n"
        "يمكنك مراجعة الطلبات واستقبال التنبيهات عند ورود إعلان من مصدر موثوق.\n\n"
        "تنبيه: لا ترسل NIE أو جواز السفر أو بيانات هوية حساسة. "
        "البوت لا يحجز الموعد ولا يتجاوز CAPTCHA؛ يفتح الموقع الرسمي لتكمل بنفسك.",
        reply_markup=main_menu()
    )

async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.effective_message.reply_text(
        "الأوامر:\n/start — القائمة الرئيسية\n/nuevo — إضافة ملف بحث\n/misavisos — عرض الملفات\n"
        "/borrar — حذف جميع ملفاتك\n\n"
        "كل ملف يحفظ إعدادات مستقلة. التنبيهات الحالية تعتمد على إعلانات يرسلها المشرف؛ "
        "لم يتم ربط البوت بعد بمصدر رسمي آلي للتحقق من توفر المواعيد.\n"
        "عند الانتقال للموقع الرسمي، أدخل البيانات وحل CAPTCHA وأكمل التأكيد بنفسك."
    )

async def begin_new(chat, context):
    context.user_data["draft"] = {}
    context.user_data["step"] = "label"
    await chat.reply_text("المرحلة 1/6: اكتب اسماً تعريفياً للملف، مثل: ملف تجريبي 1.\nلا تكتب رقم NIE أو جواز السفر.")

async def new_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await begin_new(update.effective_message, context)

async def list_profiles(chat_id, message):
    con = db()
    rows = con.execute("SELECT * FROM profiles WHERE chat_id=? AND active=1 ORDER BY id DESC", (chat_id,)).fetchall()
    con.close()
    if not rows:
        await message.reply_text("ما عندك حتى ملف محفوظ. استعمل /nuevo لإضافة ملف.")
        return
    for r in rows:
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("🔔 حالة الملف", callback_data=f"status:{r['id']}"),
             InlineKeyboardButton("🗑 حذف", callback_data=f"delete:{r['id']}")],
            [InlineKeyboardButton("🌐 فتح الموقع الرسمي", url=OFFICIAL_URL)]
        ])
        await message.reply_text(
            f"📁 CN-{r['id']:05d} — {r['label']}\n"
            f"الخدمة: {r['service']}\nالمقاطعة: {r['province']}\n"
            f"الإجراء: {r['procedure']}\nالمكتب: {r['office']}\n"
            f"الفترة: {r['period']}\nالحالة: {'نشط' if r['active'] else 'متوقف'}",
            reply_markup=kb
        )

async def my_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await list_profiles(update.effective_chat.id, update.effective_message)

async def delete_all(update: Update, context: ContextTypes.DEFAULT_TYPE):
    con = db()
    cur = con.execute("DELETE FROM profiles WHERE chat_id=?", (update.effective_chat.id,))
    con.commit(); con.close()
    context.user_data.clear()
    await update.effective_message.reply_text(f"تم حذف {cur.rowcount} ملف.")

async def callbacks(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    data = q.data or ""
    if data == "new":
        await begin_new(q.message, context); return
    if data == "list":
        await list_profiles(q.message.chat_id, q.message); return
    if data == "help":
        await help_cmd(update, context); return
    if data.startswith("delete:"):
        pid = int(data.split(":")[1])
        con = db()
        cur = con.execute("DELETE FROM profiles WHERE id=? AND chat_id=?", (pid, q.message.chat_id))
        con.commit(); con.close()
        await q.edit_message_text("تم حذف الملف." if cur.rowcount else "لم يتم العثور على الملف.")
        return
    if data.startswith("status:"):
        pid = int(data.split(":")[1])
        con = db()
        r = con.execute("SELECT * FROM profiles WHERE id=? AND chat_id=?", (pid, q.message.chat_id)).fetchone()
        notices = con.execute("SELECT notice_text,created_at FROM notices WHERE profile_id=? ORDER BY id DESC LIMIT 5", (pid,)).fetchall()
        con.close()
        if not r:
            await q.message.reply_text("الملف غير موجود."); return
        text = f"حالة CN-{pid:05d}: نشط\nالمقاطعة: {r['province']}\nالمكتب: {r['office']}\n"
        text += "\nآخر التنبيهات:\n" + ("\n".join(f"• {n['created_at']}: {n['notice_text'][:250]}" for n in notices) if notices else "لا توجد تنبيهات بعد.")
        await q.message.reply_text(text, reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("فتح الموقع الرسمي", url=OFFICIAL_URL)]]))
        return

def keyboard(options, prefix):
    return InlineKeyboardMarkup([[InlineKeyboardButton(x, callback_data=f"{prefix}:{i}")] for i, x in enumerate(options)])

async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    step = context.user_data.get("step")
    draft = context.user_data.get("draft", {})
    value = re.sub(r"\s+", " ", (msg.text or "").strip())[:100]
    if step == "label":
        if len(value) < 2:
            await msg.reply_text("كتب اسماً تعريفياً واضحاً."); return
        draft["label"] = value
        context.user_data["step"] = "service"
        await msg.reply_text("المرحلة 2/6: اختار نوع الخدمة.", reply_markup=keyboard(["Extranjería", "Registro Civil", "DGT"], "service"))
    elif step == "province":
        if len(value) < 2:
            await msg.reply_text("كتب اسم المقاطعة."); return
        draft["province"] = value
        context.user_data["step"] = "procedure"
        await msg.reply_text("المرحلة 4/6: اختار الإجراء.", reply_markup=keyboard(PROCEDURES, "procedure"))
    elif step == "office_name":
        if len(value) < 2:
            await msg.reply_text("كتب اسم المكتب."); return
        draft["office"] = value
        context.user_data["step"] = "period"
        await msg.reply_text("المرحلة 6/6: اختار الفترة المفضلة.", reply_markup=keyboard(PERIODS, "period"))
    else:
        if update.effective_chat.id in ADMIN_IDS:
            await admin_announcement(update, context)
        else:
            await msg.reply_text("استعمل أزرار القائمة أو /nuevo لإضافة ملف.")

async def choose(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query; await q.answer()
    data = q.data.split(":")
    kind, idx = data[0], int(data[1])
    draft = context.user_data.setdefault("draft", {})
    if kind == "service":
        draft["service"] = ["Extranjería", "Registro Civil", "DGT"][idx]
        context.user_data["step"] = "province"
        await q.message.reply_text("المرحلة 3/6: اختار المقاطعة أو كتب اسمها.", reply_markup=keyboard(PROVINCES + ["أي مقاطعة"], "province_pick"))
    elif kind == "province_pick":
        draft["province"] = PROVINCES[idx] if idx < len(PROVINCES) else "أي مقاطعة"
        context.user_data["step"] = "procedure"
        await q.message.reply_text("المرحلة 4/6: اختار الإجراء.", reply_markup=keyboard(PROCEDURES, "procedure"))
    elif kind == "procedure":
        draft["procedure"] = PROCEDURES[idx]
        context.user_data["step"] = "office_choice"
        await q.message.reply_text("المرحلة 5/6: اختار المكتب.", reply_markup=keyboard(["جميع المكاتب", "مكتب محدد"], "office_choice"))
    elif kind == "office_choice":
        if idx == 0:
            draft["office"] = "جميع المكاتب"
            context.user_data["step"] = "period"
            await q.message.reply_text("المرحلة 6/6: اختار الفترة المفضلة.", reply_markup=keyboard(PERIODS, "period"))
        else:
            context.user_data["step"] = "office_name"
            await q.message.reply_text("كتب اسم المكتب المطلوب.")
    elif kind == "period":
        draft["period"] = PERIODS[idx]
        con = db()
        cur = con.execute(
            "INSERT INTO profiles(chat_id,label,service,province,procedure,office,period) VALUES(?,?,?,?,?,?,?)",
            (q.message.chat_id, draft["label"], draft["service"], draft["province"], draft["procedure"], draft["office"], draft["period"])
        )
        pid = cur.lastrowid; con.commit(); con.close()
        context.user_data.pop("step", None); context.user_data.pop("draft", None)
        await q.message.reply_text(
            f"تم حفظ الملف بنجاح ✅\nCN-{pid:05d} — {draft['label']}\n"
            f"{draft['service']} | {draft['province']}\n{draft['procedure']} | {draft['office']}\n"
            f"الفترة: {draft['period']}\n\n"
            "سيصلك تنبيه عند ورود إعلان مطابق من المشرف. هذا ليس رصداً آلياً للموقع الرسمي.",
            reply_markup=main_menu()
        )

async def admin_announcement(update, context):
    text = update.effective_message.text or ""
    if not re.search(r"toma\s+de\s+huellas|huellas", text, re.I):
        await update.effective_message.reply_text("الإعلان غير معروف. اذكر TOMA DE HUELLAS بوضوح."); return
    m = re.search(r"(?:ciudad|provincia|المدينة|المقاطعة)\s*[:\-]\s*([^\n,;]+)", text, re.I)
    if not m:
        await update.effective_message.reply_text("أضف سطراً مثل: Provincia: Madrid"); return
    province = m.group(1).strip()
    om = re.search(r"(?:oficina|office|المكتب)\s*[:\-]\s*([^\n,;]+)", text, re.I)
    office = om.group(1).strip() if om else ""
    con = db()
    rows = con.execute("SELECT * FROM profiles WHERE active=1").fetchall()
    sent = 0
    for r in rows:
        province_ok = norm(r["province"]) in (norm(province), "أي مقاطعة", "cualquier provincia")
        office_ok = norm(r["office"]) in ("جميع المكاتب", "todos", "todas") or not office or norm(r["office"]) == norm(office)
        if province_ok and office_ok and r["procedure"] == "TOMA DE HUELLAS":
            try:
                await context.bot.send_message(r["chat_id"], f"🔔 تنبيه CitaNova\nالملف: {r['label']}\nالمقاطعة: {province}\nالمكتب: {office or 'غير محدد'}\n\n{text[:2000]}\n\nتحقق من توفر الموعد والشروط بنفسك. افتح الموقع الرسمي وأكمل CAPTCHA والتأكيد يدوياً.", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("فتح الموقع الرسمي", url=OFFICIAL_URL)]]))
                con.execute("INSERT INTO notices(profile_id,notice_text) VALUES(?,?)", (r["id"], text[:1000]))
                sent += 1
            except Exception:
                log.exception("Notification failed for profile %s", r["id"])
    con.commit(); con.close()
    await update.effective_message.reply_text(f"تم إرسال {sent} تنبيه/تنبيهات مطابقة.")

async def post_init(app):
    db().close()
    log.info("CitaNova started; official portal interaction is manual.")

def main():
    if not TOKEN:
        raise SystemExit("Set TELEGRAM_BOT_TOKEN in environment.")
    if not ADMIN_IDS:
        raise SystemExit("Set ADMIN_IDS in environment.")
    app = Application.builder().token(TOKEN).post_init(post_init).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("ayuda", help_cmd))
    app.add_handler(CommandHandler("nuevo", new_cmd))
    app.add_handler(CommandHandler("misavisos", my_cmd))
    app.add_handler(CommandHandler("borrar", delete_all))
    app.add_handler(CallbackQueryHandler(choose, pattern=r"^(service|province_pick|procedure|office_choice|period):"))
    app.add_handler(CallbackQueryHandler(callbacks))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text))
    app.run_polling(allowed_updates=Update.ALL_TYPES)

if __name__ == "__main__":
    main()
