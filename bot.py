import os
import re
import asyncio
import logging
import httpx
from telegram import Update
from telegram.ext import ApplicationBuilder, CommandHandler, MessageHandler, filters, ContextTypes

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO
)
logger = logging.getLogger(__name__)

TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN")
SMSC_LOGIN = os.getenv("SMSC_LOGIN")
SMSC_PASSWORD = os.getenv("SMSC_PASSWORD")

SMSC_SEND_URL = "https://smsc.ua/sys/send.php"
SMSC_STATUS_URL = "https://smsc.ua/sys/status.php"

# Коди статусів smsc.ua для HLR
# https://smsc.ua/api/http/statuses/
HLR_STATUS_MAP = {
    "-3": ("⏱️", "Повідомлення не доставлено (очікування)"),
    "-2": ("🔄", "Повідомлення відправляється"),
    "-1": ("🕐", "Повідомлення в черзі"),
    "0":  ("🟢", "Номер активний та доступний"),
    "1":  ("✅", "SMS доставлено (HLR підтверджено)"),
    "2":  ("📖", "SMS прочитано"),
    "3":  ("🔄", "SMS перенаправлено"),
    "20": ("🔴", "Номер недоступний (телефон вимкнено або поза зоною)"),
    "22": ("⚫", "Номер не існує або заблокований"),
    "23": ("⚫", "Номер не існує у базі оператора"),
    "24": ("⚫", "Помилковий номер телефону"),
    "25": ("🚫", "Заблоковано оператором"),
}

FLAG_MAP = {
    "Украина": "🇺🇦", "Ukraine": "🇺🇦",
    "Россия": "🇷🇺", "Russia": "🇷🇺",
    "США": "🇺🇸", "United States": "🇺🇸",
    "Германия": "🇩🇪", "Germany": "🇩🇪",
    "Польша": "🇵🇱", "Poland": "🇵🇱",
    "Великобритания": "🇬🇧", "United Kingdom": "🇬🇧",
}

def clean_phone(text: str) -> str:
    cleaned = re.sub(r"[^\d]", "", text.strip())
    return cleaned

def flag(country: str) -> str:
    return FLAG_MAP.get(country, "🌍")

async def send_hlr(phone: str) -> dict:
    """Крок 1 — відправити HLR запит, отримати ID"""
    params = {
        "login": SMSC_LOGIN,
        "psw": SMSC_PASSWORD,
        "phones": phone,
        "hlr": "1",
        "fmt": "3",
    }
    async with httpx.AsyncClient(timeout=15, verify=False) as client:
        resp = await client.get(SMSC_SEND_URL, params=params)
        resp.raise_for_status()
        data = resp.json()
        logger.info(f"HLR send response: {data}")
        return data

async def get_hlr_status(phone: str, msg_id: str) -> dict:
    """Крок 2 — отримати статус HLR за ID"""
    params = {
        "login": SMSC_LOGIN,
        "psw": SMSC_PASSWORD,
        "phone": phone,
        "id": msg_id,
        "fmt": "3",
        "all": "1",  # повернути всі дані включно з оператором
    }
    async with httpx.AsyncClient(timeout=15, verify=False) as client:
        resp = await client.get(SMSC_STATUS_URL, params=params)
        resp.raise_for_status()
        data = resp.json()
        logger.info(f"HLR status response: {data}")
        return data

def format_result(status_data: dict, phone: str) -> str:
    if "error" in status_data:
        error_code = status_data.get("error_code", "")
        error_msg = status_data.get("error", "Невідома помилка")
        if str(error_code) == "4":
            return "❌ Перевищено ліміт запитів. Спробуйте через хвилину."
        return f"❌ *Помилка API:* {error_msg} (код {error_code})"

    status_code = str(status_data.get("status", ""))
    emoji, status_text = HLR_STATUS_MAP.get(status_code, ("⚪", f"Статус: {status_code}"))

    # Дані про оператора
    country = status_data.get("country", "") or status_data.get("country_name", "")
    operator = status_data.get("operator", "") or status_data.get("mccmnc", "")
    region = status_data.get("region", "")
    imsi = status_data.get("imsi", "")
    msc = status_data.get("msc", "")  # номер MSC — є тільки якщо телефон в мережі

    lines = [
        f"{emoji} *{status_text}*\n",
        f"📞 *Номер:* `+{phone}`",
    ]

    if country:
        lines.append(f"{flag(country)} *Країна:* {country}")
    if region:
        lines.append(f"📍 *Регіон:* {region}")
    if operator:
        lines.append(f"📡 *Оператор:* {operator}")
    if imsi:
        lines.append(f"🪪 *IMSI:* `{imsi}`")
    if msc:
        lines.append(f"📶 *MSC:* `{msc}`")

    return "\n".join(lines)

# --- Handlers ---

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "👋 *Привіт! Я бот для HLR-перевірки номерів.*\n\n"
        "Надішліть номер телефону:\n"
        "`+380991234567`\n\n"
        "Перевіряю реальний стан SIM через мережу оператора:\n"
        "• 🟢 Активний та в мережі\n"
        "• 🔴 Вимкнено або поза зоною\n"
        "• ⚫ Номер не існує\n"
        "• 📡 Оператор, країна, IMSI, MSC\n\n"
        "/help — довідка",
        parse_mode="Markdown"
    )

async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "📖 *Довідка*\n\n"
        "Надішліть номер у будь-якому форматі:\n"
        "• `+380991234567`\n"
        "• `380991234567`\n"
        "• `+1 (555) 123-4567`\n\n"
        "*Як працює HLR?*\n"
        "Бот робить реальний SS7 запит до оператора через smsc.ua. "
        "Показує чи активна SIM прямо зараз, IMSI та MSC.\n\n"
        "⚡ *API:* smsc.ua",
        parse_mode="Markdown"
    )

async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = update.message.text.strip()
    phone = clean_phone(text)

    if len(phone) < 7:
        await update.message.reply_text(
            "⚠️ Схоже, це не номер телефону.\n"
            "Надішліть номер, наприклад: `+380991234567`",
            parse_mode="Markdown"
        )
        return

    msg = await update.message.reply_text("🔍 Відправляю HLR запит до оператора...")

    try:
        # Крок 1 — відправити HLR
        send_data = await send_hlr(phone)

        if "error" in send_data:
            error_code = send_data.get("error_code", "")
            if str(error_code) == "2":
                await msg.edit_text("❌ Невірний логін або пароль smsc.ua.")
            elif str(error_code) == "3":
                await msg.edit_text("❌ Недостатньо коштів на балансі smsc.ua.")
            elif str(error_code) == "7":
                await msg.edit_text("⚠️ Невірний формат номера телефону.")
            else:
                await msg.edit_text(f"❌ Помилка: {send_data.get('error')} (код {error_code})")
            return

        msg_id = str(send_data.get("id", ""))
        if not msg_id:
            await msg.edit_text("❌ Не вдалося отримати ID запиту від smsc.ua.")
            return

        # Чекаємо поки оператор відповість
        await msg.edit_text("⏳ Очікую відповідь від оператора...")
        await asyncio.sleep(4)

        # Крок 2 — отримати статус
        status_data = await get_hlr_status(phone, msg_id)

        # Якщо статус ще не готовий — чекаємо ще
        status_code = str(status_data.get("status", ""))
        if status_code in ("-1", "-2", "-3"):
            await msg.edit_text("⏳ Оператор ще обробляє запит, чекаю...")
            await asyncio.sleep(5)
            status_data = await get_hlr_status(phone, msg_id)

        result = format_result(status_data, phone)
        await msg.edit_text(result, parse_mode="Markdown")

    except httpx.HTTPStatusError as e:
        logger.error(f"HTTP error: {e}")
        await msg.edit_text(f"❌ Помилка з'єднання з API: {e.response.status_code}")
    except httpx.TimeoutException:
        await msg.edit_text("⏱️ Запит завис. Спробуйте ще раз.")
    except Exception as e:
        logger.error(f"Unexpected error: {e}", exc_info=True)
        await msg.edit_text("❌ Сталася непередбачена помилка.")

def main():
    if not TELEGRAM_TOKEN:
        raise ValueError("TELEGRAM_TOKEN не встановлено!")
    if not SMSC_LOGIN:
        raise ValueError("SMSC_LOGIN не встановлено!")
    if not SMSC_PASSWORD:
        raise ValueError("SMSC_PASSWORD не встановлено!")

    app = ApplicationBuilder().token(TELEGRAM_TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("help", help_cmd))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))

    logger.info("smsc.ua HLR бот запущено...")
    app.run_polling(drop_pending_updates=True)

if __name__ == "__main__":
    main()
