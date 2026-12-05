CitaNova Bot España — MVP Telegram

WHAT THIS VERSION DOES
- Users register a city, or choose "أي مدينة".
- Stores only Telegram chat ID and chosen city; no NIE/passport fields.
- Admin forwards/pastes an availability alert to the bot.
- The alert must contain TOMA DE HUELLAS and a clear line like:
  Ciudad: Madrid
- The bot notifies matching users and includes links found in the message.
- Users confirm any appointment themselves on the official website.

IMPORTANT LIMITATIONS
- This does NOT automatically read other bots or private Telegram channels.
- The source channel/bot must permit a supported integration, or an authorized admin
  must forward its public alert to this bot.
- This does not book appointments or bypass CAPTCHA / website protections.
- Use persistent disk/storage for citanova.sqlite3 when deploying.

SETUP
1. Create a bot with @BotFather using /newbot. Keep its token private.
2. Get your numeric Telegram user ID from a trusted ID utility bot.
3. Deploy this folder as a Python worker on a hosting provider.
4. Add environment variables:
   TELEGRAM_BOT_TOKEN = token from BotFather
   ADMIN_IDS = your numeric Telegram user ID
5. Install dependencies from requirements.txt and run: python bot.py
6. Open your new bot in Telegram and send /start.

ADMIN ALERT FORMAT
Forward an alert, or paste it with a line such as:
Ciudad: Madrid
POLICÍA — TOMA DE HUELLAS
Office details...
https://official-booking-link.example

COMMANDS
/start /nuevo /misavisos /ayuda /borrar
