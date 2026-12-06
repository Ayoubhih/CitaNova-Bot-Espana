import os
import re
import sqlite3
import logging
import asyncio
from urllib.parse import urlparse

from telegram import Update
from telegram.ext import (
    Application, CommandHandler, MessageHandler, ContextTypes, filters
)

TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
ADMIN_IDS = {
    int(x.strip()) for x in os.getenv("ADMIN_IDS", "").split(",")
    if x.strip().isdigit()
}
DB_PATH = os.getenv("DATABASE_PATH", "citanova.sqlite3")

logging.basicConfig(
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    level=logging.INFO,
)
log = logging.getLogger("citanova")


def db():
    conn = sqlite3.connect(DB_PATH)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS profiles (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            chat_id INTEGER NOT NULL,
            label TEXT NOT NULL,
            city TEXT NOT NULL,
            office TEXT NOT NULL DEFAULT 'Todos',
            procedure TEXT NOT NULL DEFAULT 'TOMA DE HUELLAS',
            active INTEGER NOT NULL DEFAULT 1,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_profiles_chat ON profiles(chat_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_profiles_city ON profiles(city)")
    conn.commit()
    return conn


def clean(value: str, limit: int = 80) -> str:
    return re.sub(r"\s+", " ", (value or "")).strip()[:limit]


def norm(value: str) -> str:
    return clean(value).casefold()


def extract_links(message) -> list[str]:
    links = []
    text = message.text or message.caption or ""
    entities = list(message.entities or []) + list(message.caption_entities or [])
    for entity in entities:
        if entity.type == "url":
            links.append(text[entity.offset:entity.offset + entity.length])
        elif entity.type == "text_link" and entity.url:
            links.append(entity.url)
    links.extend(re.findall(r"https?://[^\s<>]+", text))
    result = []
    for link in links:
        link = link.rstrip(".,);]")
        if urlparse(link).scheme in ("http", "https") and link not in result:
            result.append(link)
    return result


def all_spain(city: str) -> bool:
    return norm(city) in {"أي مدينة", "cualquier ciudad", "toda españa", "toda espana"}


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.pop("profile_step", None)
    context.user_data.pop("profile_draft", None)
    await update.effective_message.reply_text(
        "مرحبا بك في CitaNova Bot España 🇪🇸\n\n"
        "هذا البوت كينظم ملفات تنبيهات مواعيد TOMA DE HUELLAS.\n\n"
        "/nuevo — إضافة ملف جديد\n"
        "/misavisos — عرض الملفات\n"
        "/borrar — حذف جميع الملفات\n"
        "/ayuda — المساعدة\n\n"
        "مهم: ما ترسلش NIE أو جواز السفر أو معلومات هوية حساسة."
    )


async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.effective_message.reply_text(
        "إضافة ملف جديد كتكون بثلاث مراحل: اسم تعريفي، المدينة، ثم المكتب.\n"
        "يمكنك إضافة أكثر من ملف، وكل ملف كيتلقى التنبيه حسب مدينته ومكتبه.\n\n"
        "الإجراء المسجل حالياً هو TOMA DE HUELLAS.\n"
        "التنبيهات كتُرسل فقط عند وصول إعلان موثوق للبوت؛ ما كاينش حجز آلي. "
        "راجع الموقع الرسمي وأكمل CAPTCHA والتأكيد بنفسك."
    )


async def new_profile(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data["profile_step"] = "label"
    context.user_data["profile_draft"] = {}
    await update.effective_message.reply_text(
        "المرحلة 1 من 3: كتب اسماً تعريفياً للملف، مثلاً: ملف 1 أو ملف أحمد.\n"
        "استعمل اسماً مختصراً، وما تكتبش رقم NIE أو جواز السفر."
    )


async def my_profiles(update: Update, context: ContextTypes.DEFAULT_TYPE):
    conn = db()
    rows = conn.execute(
        "SELECT id, label, city, office, procedure, created_at "
        "FROM profiles WHERE chat_id=? AND active=1 ORDER BY id DESC",
        (update.effective_chat.id,),
    ).fetchall()
    conn.close()
    if not rows:
        await update.effective_message.reply_text("ما عندك حتى ملف مسجل. استعمل /nuevo لإضافة أول ملف.")
        return
    lines = ["الملفات المسجلة ديالك:"]
    for pid, label, city, office, procedure, created in rows:
        lines.append(
            f"\nCN-{pid:05d} — {label}\n"
            f"المدينة: {city}\nالمكتب: {office}\nالإجراء: {procedure}"
        )
    await update.effective_message.reply_text("\n".join(lines))


async def delete_profiles(update: Update, context: ContextTypes.DEFAULT_TYPE):
    conn = db()
    cur = conn.execute("DELETE FROM profiles WHERE chat_id=?", (update.effective_chat.id,))
    deleted = cur.rowcount
    conn.commit()
    conn.close()
    context.user_data.pop("profile_step", None)
    context.user_data.pop("profile_draft", None)
    await update.effective_message.reply_text(f"تم حذف {deleted} ملف/ملفات التنبيه من البوت.")


async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    chat_id = update.effective_chat.id
    text = clean(msg.text or msg.caption or "", 3000)

    step = context.user_data.get("profile_step")
    draft = context.user_data.setdefault("profile_draft", {})
    if step == "label":
        if len(text) < 2:
            await msg.reply_text("كتب اسماً تعريفياً واضحاً للملف.")
            return
        draft["label"] = clean(text, 60)
        context.user_data["profile_step"] = "city"
        await msg.reply_text("المرحلة 2 من 3: كتب المدينة، مثلاً Madrid أو Barcelona، أو «أي مدينة».")
        return
    if step == "city":
        if len(text) < 2:
            await msg.reply_text("كتب اسم مدينة واضح، أو «أي مدينة».")
            return
        draft["city"] = clean(text, 80)
        context.user_data["profile_step"] = "office"
        await msg.reply_text("المرحلة 3 من 3: كتب اسم المكتب، أو كتب «جميع المكاتب».")
        return
    if step == "office":
        if len(text) < 2:
            await msg.reply_text("كتب اسم المكتب أو «جميع المكاتب».")
            return
        draft["office"] = clean(text, 100)
        conn = db()
        cur = conn.execute(
            "INSERT INTO profiles(chat_id,label,city,office,procedure) VALUES(?,?,?,?,?)",
            (chat_id, draft["label"], draft["city"], draft["office"], "TOMA DE HUELLAS"),
        )
        profile_id = cur.lastrowid
        conn.commit()
        conn.close()
        context.user_data.pop("profile_step", None)
        context.user_data.pop("profile_draft", None)
        await msg.reply_text(
            "تسجل الملف بنجاح ✅\n\n"
            f"الرمز: CN-{profile_id:05d}\n"
            f"الملف: {draft.get('label', 'ملف')}\n"
            f"المدينة: {draft.get('city', '')}\n"
            f"المكتب: {draft.get('office', '')}\n"
            "الإجراء: TOMA DE HUELLAS\n\n"
            "استعمل /nuevo لإضافة ملف آخر أو /misavisos لعرض الملفات."
        )
        return

    # Admin alert format: TOMA DE HUELLAS + Ciudad: Madrid + optional Oficina: ...
    if chat_id in ADMIN_IDS:
        if not text:
            return
        if not re.search(r"huellas|toma\s+de\s+huellas", text, re.I):
            await msg.reply_text("ما بانش فالنص أنه إعلان TOMA DE HUELLAS؛ ما تصيفط حتى تنبيه.")
            return
        city_match = re.search(r"(?:ciudad|localidad|city|المدينة)\s*[:\-]\s*([^\n|,;]+)", text, re.I)
        if not city_match:
            await msg.reply_text("ما قدرتش نحدد المدينة. زيد سطر واضح بحال: Ciudad: Madrid")
            return
        city = clean(city_match.group(1), 80)
        office_match = re.search(r"(?:oficina|office|المكتب)\s*[:\-]\s*([^\n|,;]+)", text, re.I)
        office = clean(office_match.group(1), 100) if office_match else ""
        links = extract_links(msg)
        conn = db()
        rows = conn.execute(
            "SELECT DISTINCT chat_id,label,city,office FROM profiles WHERE active=1"
        ).fetchall()
        conn.close()
        sent = 0
        for target_chat, label, wanted_city, wanted_office in rows:
            city_match_ok = all_spain(wanted_city) or norm(wanted_city) == norm(city)
            office_match_ok = (
                norm(wanted_office) in {"جميع المكاتب", "todos", "todas", "cualquier oficina"}
                or not office
                or norm(wanted_office) == norm(office)
            )
            if city_match_ok and office_match_ok:
                body = (
                    "🔔 إعلان موعد محتمل — CitaNova\n\n"
                    f"الملف: {label}\nالمدينة: {city}\n"
                    f"المكتب: {office or 'غير محدد في الإعلان'}\n"
                    "الإجراء: TOMA DE HUELLAS\n\n"
                    f"{text[:2500]}\n\n"
                    "تحقق من المكتب والاختصاص والشروط؛ التنبيه لا يضمن بقاء الموعد متاحاً."
                )
                if links:
                    body += "\n\nروابط الإعلان:\n" + "\n".join(links[:5])
                try:
                    await context.bot.send_message(
                        chat_id=target_chat, text=body, disable_web_page_preview=True
                    )
                    sent += 1
                except Exception:
                    log.exception("Could not notify chat %s", target_chat)
        await msg.reply_text(f"تمت معالجة الإعلان. عدد التنبيهات المرسلة: {sent}")
        return

    await msg.reply_text("استعمل /nuevo لإضافة ملف، أو /misavisos لعرض الملفات، أو /ayuda للمساعدة.")


async def post_init(app: Application):
    db().close()
    log.info("CitaNova started")


def main():
    if not TOKEN:
        raise SystemExit("Set TELEGRAM_BOT_TOKEN in your hosting environment.")
    if not ADMIN_IDS:
        raise SystemExit("Set ADMIN_IDS with your Telegram numeric user ID.")
    app = Application.builder().token(TOKEN).post_init(post_init).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("ayuda", help_cmd))
    app.add_handler(CommandHandler("nuevo", new_profile))
    app.add_handler(CommandHandler("misavisos", my_profiles))
    app.add_handler(CommandHandler("borrar", delete_profiles))
    app.add_handler(MessageHandler(filters.TEXT | filters.CAPTION, handle_text))
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        app.run_polling(allowed_updates=Update.ALL_TYPES)
    finally:
        if not loop.is_closed():
            loop.close()


if __name__ == "__main__":
    main()
