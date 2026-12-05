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
    level=logging.INFO
)
log = logging.getLogger("citanova")

def db():
    conn = sqlite3.connect(DB_PATH)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS requests (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            chat_id INTEGER NOT NULL,
            city TEXT NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.commit()
    return conn

def clean_city(value: str) -> str:
    value = re.sub(r"\s+", " ", value).strip()
    return value[:80]

def norm(value: str) -> str:
    return re.sub(r"\s+", " ", value.casefold()).strip()

def extract_links(message) -> list[str]:
    links = []
    text = message.text or message.caption or ""
    entities = list(message.entities or []) + list(message.caption_entities or [])
    for entity in entities:
        if entity.type == "url":
            links.append(text[entity.offset:entity.offset + entity.length])
        elif entity.type == "text_link" and entity.url:
            links.append(entity.url)
    # Include plain URLs if present in text.
    links.extend(re.findall(r"https?://[^\s<>]+", text))
    result = []
    for link in links:
        link = link.rstrip(".,);]")
        if urlparse(link).scheme in ("http", "https") and link not in result:
            result.append(link)
    return result

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.pop("awaiting_city", None)
    await update.message.reply_text(
        "مرحبا بك في CitaNova Bot España 🇪🇸\n\n"
        "كنعاونك توصلك تنبيهات مواعيد TOMA DE HUELLAS.\n"
        "اضغط /nuevo باش تسجل المدينة ديالك.\n"
        "/misavisos — الطلبات المسجلة\n"
        "/ayuda — طريقة الاستعمال\n\n"
        "مهم: ما ترسلش NIE أو جواز السفر أو معلومات شخصية حساسة."
    )

async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "طريقة الاستعمال:\n"
        "1) اضغط /nuevo.\n"
        "2) كتب اسم المدينة، أو كتب: أي مدينة.\n"
        "3) غادي توصلك رسالة إلا وصل إعلان مناسب للبوت.\n\n"
        "التنبيهات ما كتضمنش توفر الموعد؛ خاصك تراجع الموقع الرسمي وتأكد الحجز بنفسك."
    )

async def new_request(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data["awaiting_city"] = True
    await update.message.reply_text(
        "كتب اسم المدينة اللي باغي، أو كتب «أي مدينة» باش توصلك تنبيهات من جميع إسبانيا."
    )

async def my_requests(update: Update, context: ContextTypes.DEFAULT_TYPE):
    conn = db()
    rows = conn.execute(
        "SELECT id, city, created_at FROM requests WHERE chat_id=? ORDER BY id DESC",
        (update.effective_chat.id,)
    ).fetchall()
    conn.close()
    if not rows:
        await update.message.reply_text("ما عندك حتى طلب مسجل. استعمل /nuevo.")
        return
    lines = ["الطلبات المسجلة ديالك:"]
    for rid, city, created in rows:
        lines.append(f"#{rid} — {city} ({created})")
    await update.message.reply_text("\n".join(lines))

async def delete_requests(update: Update, context: ContextTypes.DEFAULT_TYPE):
    conn = db()
    conn.execute("DELETE FROM requests WHERE chat_id=?", (update.effective_chat.id,))
    conn.commit()
    conn.close()
    await update.message.reply_text("تم حذف طلبات التنبيه ديالك من قاعدة بيانات هاد البوت.")

async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    chat_id = update.effective_chat.id
    text = (msg.text or msg.caption or "").strip()

    if context.user_data.get("awaiting_city"):
        city = clean_city(text)
        if len(city) < 2:
            await msg.reply_text("كتب اسم مدينة واضح، أو «أي مدينة».")
            return
        conn = db()
        cur = conn.execute(
            "INSERT INTO requests(chat_id, city) VALUES (?, ?)",
            (chat_id, city)
        )
        request_id = cur.lastrowid
        conn.commit()
        conn.close()
        context.user_data.pop("awaiting_city", None)
        await msg.reply_text(
            f"تسجل الطلب ديالك بنجاح ✅\n"
            f"الرمز الداخلي: CN-{request_id:05d}\n"
            f"المدينة: {city}\n"
            f"النوع: TOMA DE HUELLAS\n\n"
            "غادي توصلك تنبيهات إلا توصل البوت بإعلان مناسب."
        )
        return

    # Only admins can publish alerts by forwarding a source post to the bot.
    if chat_id in ADMIN_IDS:
        if not text:
            return
        if not re.search(r"huellas|toma\s+de\s+huellas", text, re.I):
            await msg.reply_text("ما بانش فالنص أنه إعلان TOMA DE HUELLAS؛ ما تصيفط حتى تنبيه.")
            return
        links = extract_links(msg)
        # City is extracted from common Spanish alert formats or admin may prefix CITY:
        city_match = re.search(r"(?:ciudad|localidad|city)\s*[:\-]\s*([^\n|,;]+)", text, re.I)
        city = clean_city(city_match.group(1)) if city_match else ""
        if not city:
            await msg.reply_text(
                "وصلني الإعلان، ولكن ما قدرتش نحدد المدينة بشكل موثوق.\n"
                "عاود صيفطو مع سطر واضح بحال: Ciudad: Madrid"
            )
            return
        conn = db()
        rows = conn.execute("SELECT chat_id, city FROM requests").fetchall()
        conn.close()
        sent = 0
        for target_chat, wanted_city in rows:
            if norm(wanted_city) in ("أي مدينة", "cualquier ciudad", "toda españa", "toda espana") or norm(wanted_city) == norm(city):
                body = (
                    "🔔 إعلان موعد محتمل — CitaNova\n\n"
                    f"المدينة: {city}\n"
                    "الإجراء: TOMA DE HUELLAS\n\n"
                    f"{text[:3000]}\n\n"
                    "تحقق من المكتب والاختصاص والشروط قبل الحجز. التنبيه لا يعني أن الموعد ما زال متاحاً."
                )
                if links:
                    body += "\n\nروابط الإعلان:\n" + "\n".join(links[:5])
                try:
                    await context.bot.send_message(chat_id=target_chat, text=body, disable_web_page_preview=True)
                    sent += 1
                except Exception:
                    log.exception("Could not notify chat %s", target_chat)
        await msg.reply_text(f"تمت معالجة الإعلان. عدد التنبيهات المرسلة: {sent}")
        return

    await msg.reply_text("استعمل /nuevo باش تسجل المدينة، أو /ayuda للمساعدة.")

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
    app.add_handler(CommandHandler("nuevo", new_request))
    app.add_handler(CommandHandler("misavisos", my_requests))
    app.add_handler(CommandHandler("borrar", delete_requests))
    app.add_handler(MessageHandler(filters.TEXT | filters.CAPTION, handle_text))
    # Register an event loop explicitly for hosts where get_event_loop()
    # no longer creates one automatically.
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        app.run_polling(allowed_updates=Update.ALL_TYPES)
    finally:
        if not loop.is_closed():
            loop.close()

if __name__ == "__main__":
    main()
