import os
import re
import sqlite3
import logging
import asyncio
from pathlib import Path
from datetime import datetime

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application, CommandHandler, MessageHandler, CallbackQueryHandler,
    ContextTypes, filters,
)

TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
ADMIN_IDS = {
    int(value.strip())
    for value in os.getenv("ADMIN_IDS", "").split(",")
    if value.strip().isdigit()
}
DB_PATH = os.getenv("DATABASE_PATH", "citanova.sqlite3").strip() or "citanova.sqlite3"
OFFICIAL_URL = "https://sede.administracionespublicas.gob.es/pagina/index/directorio/icpplus"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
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
    "Baleares", "Ceuta", "Melilla",
]
SERVICES = ["Extranjería", "Registro Civil", "DGT"]
PROCEDURES = ["TOMA DE HUELLAS", "Autorización de regreso", "Certificado UE", "Otros trámites"]
PERIODS = ["أي وقت", "الصباح", "بعد الظهر"]


def open_db():
    """Open DB and safely migrate older CitaNova schemas without deleting rows."""
    path = Path(DB_PATH)
    if str(path.parent) not in ("", "."):
        path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=30000")

    conn.execute("""
        CREATE TABLE IF NOT EXISTS profiles (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            chat_id INTEGER NOT NULL,
            label TEXT NOT NULL DEFAULT 'ملف',
            city TEXT,
            office TEXT NOT NULL DEFAULT 'جميع المكاتب',
            procedure TEXT NOT NULL DEFAULT 'TOMA DE HUELLAS',
            active INTEGER NOT NULL DEFAULT 1,
            created_at TEXT
        )
    """)
    columns = {row[1] for row in conn.execute("PRAGMA table_info(profiles)").fetchall()}

    # Add missing columns using ALTER definitions SQLite accepts on existing tables.
    additions = {
        "chat_id": "INTEGER NOT NULL DEFAULT 0",
        "label": "TEXT NOT NULL DEFAULT 'ملف'",
        "city": "TEXT",
        "province": "TEXT",
        "service": "TEXT NOT NULL DEFAULT 'Extranjería'",
        "procedure": "TEXT NOT NULL DEFAULT 'TOMA DE HUELLAS'",
        "office": "TEXT NOT NULL DEFAULT 'جميع المكاتب'",
        "period": "TEXT NOT NULL DEFAULT 'أي وقت'",
        "active": "INTEGER NOT NULL DEFAULT 1",
        "created_at": "TEXT",
    }
    for name, definition in additions.items():
        if name not in columns:
            conn.execute(f"ALTER TABLE profiles ADD COLUMN {name} {definition}")

    # Preserve the city values from the original three-step bot.
    conn.execute(
        "UPDATE profiles SET province=city "
        "WHERE (province IS NULL OR province='') AND city IS NOT NULL"
    )
    conn.execute(
        "UPDATE profiles SET city=province "
        "WHERE (city IS NULL OR city='') AND province IS NOT NULL"
    )
    conn.execute("UPDATE profiles SET created_at=CURRENT_TIMESTAMP WHERE created_at IS NULL OR created_at=''")

    conn.execute("""
        CREATE TABLE IF NOT EXISTS notices (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            profile_id INTEGER NOT NULL,
            notice_text TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_profiles_chat ON profiles(chat_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_profiles_province ON profiles(province)")
    conn.commit()
    return conn


def norm(value):
    return re.sub(r"\s+", " ", (value or "").strip()).casefold()


def keyboard(options, prefix):
    rows = []
    for start in range(0, len(options), 2):
        row = [InlineKeyboardButton(value, callback_data=f"{prefix}:{i}")
               for i, value in enumerate(options[start:start + 2], start)]
        rows.append(row)
    return InlineKeyboardMarkup(rows)


def main_menu():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🔎 إضافة ملف بحث", callback_data="menu:new")],
        [InlineKeyboardButton("📁 ملفاتي وطلباتي", callback_data="menu:list")],
        [InlineKeyboardButton("🌐 فتح الموقع الرسمي", url=OFFICIAL_URL)],
        [InlineKeyboardButton("ℹ️ المساعدة", callback_data="menu:help")],
    ])


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.pop("step", None)
    context.user_data.pop("draft", None)
    await update.effective_message.reply_text(
        "مرحبا بك في CitaNova Bot España 🇪🇸\n\n"
        "ينظم ملفات البحث والتنبيهات حسب المقاطعة والإجراء والمكتب.\n"
        "لا ترسل NIE أو جواز السفر أو معلومات هوية حساسة.\n\n"
        "البوت لا يحجز المواعيد ولا يتجاوز CAPTCHA. عند فتح الموقع الرسمي، "
        "أكمل التحقق والتأكيد بنفسك.",
        reply_markup=main_menu(),
    )


async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.effective_message.reply_text(
        "الأوامر المتاحة:\n"
        "/start — القائمة الرئيسية\n"
        "/nuevo — إضافة ملف\n"
        "/misavisos — عرض الملفات\n"
        "/borrar — حذف جميع ملفاتك\n"
        "/ayuda — المساعدة\n\n"
        "التنبيهات الحالية تُرسل عند إدخال إعلان من المشرف؛ لا توجد مراقبة آلية "
        "للموقع الرسمي أو حجز تلقائي."
    )


async def begin_new(message, context):
    context.user_data["draft"] = {}
    context.user_data["step"] = "label"
    await message.reply_text(
        "المرحلة 1/6: اكتب اسماً تعريفياً للملف، مثل: ملف تجريبي 1.\n"
        "لا تكتب رقم NIE أو جواز السفر."
    )


async def new_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await begin_new(update.effective_message, context)


async def list_profiles(chat_id, message):
    conn = open_db()
    rows = conn.execute(
        "SELECT * FROM profiles WHERE chat_id=? AND active=1 ORDER BY id DESC",
        (chat_id,),
    ).fetchall()
    conn.close()
    if not rows:
        await message.reply_text("ما عندك حتى ملف محفوظ. استعمل /nuevo لإضافة ملف.")
        return
    for row in rows:
        profile_id = row["id"]
        markup = InlineKeyboardMarkup([
            [InlineKeyboardButton("🔔 حالة الملف", callback_data=f"status:{profile_id}"),
             InlineKeyboardButton("🗑 حذف", callback_data=f"delete:{profile_id}")],
            [InlineKeyboardButton("🌐 فتح الموقع الرسمي", url=OFFICIAL_URL)],
        ])
        await message.reply_text(
            f"📁 CN-{profile_id:05d} — {row['label']}\n"
            f"الخدمة: {row['service']}\nالمقاطعة: {row['province'] or row['city'] or 'غير محددة'}\n"
            f"الإجراء: {row['procedure']}\nالمكتب: {row['office']}\n"
            f"الفترة: {row['period']}\nالحالة: {'نشط' if row['active'] else 'متوقف'}",
            reply_markup=markup,
        )


async def my_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await list_profiles(update.effective_chat.id, update.effective_message)


async def delete_all(update: Update, context: ContextTypes.DEFAULT_TYPE):
    conn = open_db()
    cursor = conn.execute("DELETE FROM profiles WHERE chat_id=?", (update.effective_chat.id,))
    deleted = cursor.rowcount
    conn.commit()
    conn.close()
    context.user_data.pop("step", None)
    context.user_data.pop("draft", None)
    await update.effective_message.reply_text(f"تم حذف {deleted} ملف.")


async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    message = update.effective_message
    if not message or not message.text:
        return
    text = re.sub(r"\s+", " ", message.text.strip())[:200]
    step = context.user_data.get("step")
    draft = context.user_data.get("draft", {})

    if step == "label":
        if len(text) < 2:
            await message.reply_text("كتب اسماً تعريفياً واضحاً.")
            return
        draft["label"] = text
        context.user_data["step"] = "service"
        await message.reply_text("المرحلة 2/6: اختار نوع الخدمة.", reply_markup=keyboard(SERVICES, "service"))
        return

    if step == "province":
        if len(text) < 2:
            await message.reply_text("كتب اسم المقاطعة.")
            return
        draft["province"] = text
        context.user_data["step"] = "procedure"
        await message.reply_text("المرحلة 4/6: اختار الإجراء.", reply_markup=keyboard(PROCEDURES, "procedure"))
        return

    if step == "office_name":
        if len(text) < 2:
            await message.reply_text("كتب اسم المكتب.")
            return
        draft["office"] = text
        context.user_data["step"] = "period"
        await message.reply_text("المرحلة 6/6: اختار الفترة.", reply_markup=keyboard(PERIODS, "period"))
        return

    if message.chat_id in ADMIN_IDS and text:
        await admin_announcement(update, context)
    else:
        await message.reply_text("استعمل /nuevo لإضافة ملف أو /misavisos لعرض الملفات.")


async def choose(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    raw = query.data or ""
    try:
        kind, index_text = raw.split(":", 1)
        index = int(index_text)
    except (ValueError, TypeError):
        await query.message.reply_text("وقع خطأ في الاختيار. استعمل /nuevo للبدء من جديد.")
        return

    draft = context.user_data.get("draft")
    if not isinstance(draft, dict):
        await query.message.reply_text("انتهت جلسة إضافة الملف. استعمل /nuevo للبدء من جديد.")
        return

    if kind == "service" and 0 <= index < len(SERVICES):
        draft["service"] = SERVICES[index]
        context.user_data["step"] = "province"
        await query.message.reply_text(
            "المرحلة 3/6: اختار المقاطعة أو كتب اسمها.",
            reply_markup=keyboard(PROVINCES + ["أي مقاطعة"], "province_pick"),
        )
    elif kind == "province_pick" and 0 <= index <= len(PROVINCES):
        draft["province"] = PROVINCES[index] if index < len(PROVINCES) else "أي مقاطعة"
        context.user_data["step"] = "procedure"
        await query.message.reply_text("المرحلة 4/6: اختار الإجراء.", reply_markup=keyboard(PROCEDURES, "procedure"))
    elif kind == "procedure" and 0 <= index < len(PROCEDURES):
        draft["procedure"] = PROCEDURES[index]
        context.user_data["step"] = "office_choice"
        await query.message.reply_text(
            "المرحلة 5/6: اختار المكتب.",
            reply_markup=keyboard(["جميع المكاتب", "مكتب محدد"], "office_choice"),
        )
    elif kind == "office_choice" and index in (0, 1):
        if index == 0:
            draft["office"] = "جميع المكاتب"
            context.user_data["step"] = "period"
            await query.message.reply_text("المرحلة 6/6: اختار الفترة المفضلة.", reply_markup=keyboard(PERIODS, "period"))
        else:
            context.user_data["step"] = "office_name"
            await query.message.reply_text("كتب اسم المكتب المطلوب.")
    elif kind == "period" and 0 <= index < len(PERIODS):
        # Save first, and only clear the draft after a successful database commit.
        draft["period"] = PERIODS[index]
        required = ("label", "service", "province", "procedure", "office", "period")
        missing = [key for key in required if not draft.get(key)]
        if missing:
            await query.message.reply_text(
                "مازال شي اختيار ناقص. استعمل /nuevo وعاود العملية من البداية."
            )
            context.user_data.pop("draft", None)
            context.user_data.pop("step", None)
            return
        conn = None
        try:
            conn = open_db()
            cursor = conn.execute(
                "INSERT INTO profiles(chat_id,label,service,province,city,procedure,office,period,active) "
                "VALUES(?,?,?,?,?,?,?,?,1)",
                (query.message.chat_id, draft["label"], draft["service"], draft["province"],
                 draft["province"], draft["procedure"], draft["office"], draft["period"]),
            )
            profile_id = cursor.lastrowid
            conn.commit()
        except Exception:
            if conn:
                conn.rollback()
            log.exception("Could not save profile")
            await query.message.reply_text(
                "ما قدرناش نحفظو الملف بسبب خطأ تقني. معلوماتك ما تضاعتش من هاد الجلسة؛ "
                "تواصل مع المشرف قبل إعادة المحاولة."
            )
            return
        finally:
            if conn:
                conn.close()

        saved = dict(draft)
        context.user_data.pop("step", None)
        context.user_data.pop("draft", None)
        await query.message.reply_text(
            f"تم حفظ الملف بنجاح ✅\nCN-{profile_id:05d} — {saved['label']}\n"
            f"{saved['service']} | {saved['province']}\n"
            f"{saved['procedure']} | {saved['office']}\nالفترة: {saved['period']}\n\n"
            "التنبيهات تعتمد على إعلانات المشرف، وليست رصداً آلياً للموقع الرسمي.",
            reply_markup=main_menu(),
        )
    else:
        await query.message.reply_text("هاد الاختيار ما بقاش صالح. استعمل /nuevo للبدء من جديد.")


async def callbacks(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    data = query.data or ""
    if data == "menu:new":
        await begin_new(query.message, context)
    elif data == "menu:list":
        await list_profiles(query.message.chat_id, query.message)
    elif data == "menu:help":
        await query.message.reply_text(
            "الأوامر: /start /nuevo /misavisos /borrar /ayuda\n"
            "لا ترسل بيانات الهوية. لا يوجد حجز آلي أو تجاوز CAPTCHA."
        )
    elif data.startswith("delete:"):
        try:
            profile_id = int(data.split(":", 1)[1])
        except ValueError:
            return
        conn = open_db()
        cursor = conn.execute("DELETE FROM profiles WHERE id=? AND chat_id=?", (profile_id, query.message.chat_id))
        deleted = cursor.rowcount
        conn.commit()
        conn.close()
        await query.edit_message_text("تم حذف الملف." if deleted else "الملف غير موجود.")
    elif data.startswith("status:"):
        try:
            profile_id = int(data.split(":", 1)[1])
        except ValueError:
            return
        conn = open_db()
        row = conn.execute("SELECT * FROM profiles WHERE id=? AND chat_id=?", (profile_id, query.message.chat_id)).fetchone()
        notices = conn.execute(
            "SELECT notice_text,created_at FROM notices WHERE profile_id=? ORDER BY id DESC LIMIT 5",
            (profile_id,),
        ).fetchall()
        conn.close()
        if not row:
            await query.message.reply_text("الملف غير موجود.")
            return
        recent = "\n".join(f"• {item['created_at']}: {item['notice_text'][:180]}" for item in notices) or "لا توجد تنبيهات بعد."
        await query.message.reply_text(
            f"حالة CN-{profile_id:05d}: {'نشط' if row['active'] else 'متوقف'}\n"
            f"المقاطعة: {row['province']}\nالمكتب: {row['office']}\n\nآخر التنبيهات:\n{recent}",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("فتح الموقع الرسمي", url=OFFICIAL_URL)]])
        )


async def admin_announcement(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = update.effective_message.text or ""
    if not re.search(r"toma\s+de\s+huellas|huellas", text, re.I):
        await update.effective_message.reply_text("الإعلان غير معروف. اذكر TOMA DE HUELLAS بوضوح.")
        return
    match = re.search(r"(?:ciudad|provincia|المدينة|المقاطعة)\s*[:\-]\s*([^\n,;]+)", text, re.I)
    if not match:
        await update.effective_message.reply_text("أضف سطراً واضحاً مثل: Provincia: Madrid")
        return
    province = match.group(1).strip()
    office_match = re.search(r"(?:oficina|office|المكتب)\s*[:\-]\s*([^\n,;]+)", text, re.I)
    office = office_match.group(1).strip() if office_match else ""
    conn = open_db()
    rows = conn.execute("SELECT * FROM profiles WHERE active=1 AND procedure='TOMA DE HUELLAS'").fetchall()
    sent = 0
    for row in rows:
        wanted_province = row["province"] or row["city"] or ""
        province_ok = norm(wanted_province) in (norm(province), norm("أي مقاطعة"), norm("cualquier provincia"))
        office_ok = norm(row["office"]) in (norm("جميع المكاتب"), norm("todos"), norm("todas")) or not office or norm(row["office"]) == norm(office)
        if province_ok and office_ok:
            try:
                await context.bot.send_message(
                    chat_id=row["chat_id"],
                    text=(f"🔔 تنبيه CitaNova\nالملف: {row['label']}\nالمقاطعة: {province}\n"
                          f"المكتب: {office or 'غير محدد'}\n\n{text[:1800]}\n\n"
                          "تحقق بنفسك من توفر الموعد والشروط. أكمل CAPTCHA والتأكيد يدوياً."),
                    reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("فتح الموقع الرسمي", url=OFFICIAL_URL)]]),
                )
                conn.execute("INSERT INTO notices(profile_id,notice_text) VALUES(?,?)", (row["id"], text[:1000]))
                sent += 1
            except Exception:
                log.exception("Notification failed for profile %s", row["id"])
    conn.commit()
    conn.close()
    await update.effective_message.reply_text(f"تمت معالجة الإعلان. التنبيهات المرسلة: {sent}.")


async def post_init(app: Application):
    conn = open_db()
    conn.close()
    log.info("CitaNova started. Manual portal completion required.")


def main():
    if not TOKEN:
        raise SystemExit("Missing TELEGRAM_BOT_TOKEN environment variable.")
    if not ADMIN_IDS:
        raise SystemExit("Missing ADMIN_IDS environment variable (Telegram numeric ID).")

    app = Application.builder().token(TOKEN).post_init(post_init).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("ayuda", help_cmd))
    app.add_handler(CommandHandler("nuevo", new_cmd))
    app.add_handler(CommandHandler("misavisos", my_cmd))
    app.add_handler(CommandHandler("borrar", delete_all))
    app.add_handler(CallbackQueryHandler(choose, pattern=r"^(service|province_pick|procedure|office_choice|period):"))
    app.add_handler(CallbackQueryHandler(callbacks, pattern=r"^(menu:|delete:|status:)"))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text))

    # Create an explicit event loop for Python runtimes where get_event_loop() no longer creates one.
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        app.run_polling(allowed_updates=Update.ALL_TYPES)
    finally:
        if not loop.is_closed():
            loop.close()
        asyncio.set_event_loop(None)


if __name__ == "__main__":
    main()
