# import base64
import json
import logging
import os
import time

import jwt
import requests
from cryptography.hazmat.primitives import serialization
from telegram import Update
from telegram.ext import ApplicationBuilder, CommandHandler, MessageHandler, ContextTypes, filters

# Настройка логирования
logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")

# 📁 Пути к файлам
KEY_PATH = "dinky-service.key"
PROMPT_PATH = "prompt.txt"  # Путь к промпту

# 📄 Загрузка промпта
def load_prompt():
    if not os.path.exists(PROMPT_PATH):
        logging.error(f"Файл промпта не найден: {PROMPT_PATH}")
        raise FileNotFoundError(f"Файл промпта не найден: {PROMPT_PATH}")
    try:
        with open(PROMPT_PATH, "r", encoding="utf-8") as f:
            return f.read().strip()
    except Exception as e:
        logging.error(f"Ошибка чтения промпта: {e}")
        raise

# 📌 Загружаем промпт при старте
try:
    INTRO_PROMPT = load_prompt()
except Exception as e:
    logging.critical(f"Не удалось загрузить промпт. Остановка бота: {e}")
    exit(1)

# ✅ Проверка ключа сервисного аккаунта
def validate_sa_key(sa_key):
    required_fields = ["id", "service_account_id", "private_key"]
    missing = [f for f in required_fields if f not in sa_key]
    if missing:
        raise ValueError(f"В ключе сервисного аккаунта отсутствуют поля: {missing}")

# 🧠 Получение IAM_TOKEN через сервисный аккаунт
def get_iam_token_from_sa_key():
    if not os.path.exists(KEY_PATH):
        raise FileNotFoundError(f"Файл ключа сервисного аккаунта не найден: {KEY_PATH}")

    with open(KEY_PATH, "r") as f:
        sa_key = json.load(f)

    validate_sa_key(sa_key)

    private_key = serialization.load_pem_private_key(
        sa_key["private_key"].encode(),
        password=None,
    )

    now = int(time.time())
    payload = {
        "aud": "https://iam.api.cloud.yandex.net/iam/v1/tokens",
        "iss": sa_key["service_account_id"],
        "iat": now,
        "exp": now + 360
    }

    headers = {
        "kid": sa_key["id"],
        "alg": "PS256",
        "typ": "JWT"
    }

    encoded_jwt = jwt.encode(
        payload,
        private_key,
        algorithm="PS256",
        headers=headers
    )

    response = requests.post(
        "https://iam.api.cloud.yandex.net/iam/v1/tokens",
        json={"jwt": encoded_jwt}
    )

    if response.status_code != 200:
        raise RuntimeError(f"Ошибка получения IAM_TOKEN: {response.text}")

    return response.json()["iamToken"]

# 🧠 Подсчёт токенов
def count_tokens(text):
    return len(text.split())

# 🧠 Вызов YandexGPT (синхронный)
def get_yandexgpt_response(question, user_id, user_name):
    try:
        IAM_TOKEN = get_iam_token_from_sa_key()
        FOLDER_ID = os.getenv("FOLDER_ID", "b1g3q71a2vg9pi62md15")

        if not FOLDER_ID:
            raise ValueError("FOLDER_ID не задан")

        prompt = {
            "modelUri": f"gpt://{FOLDER_ID}/yandexgpt-lite/latest",
            "completionOptions": {
                "temperature": 0.7,
                "maxTokens": 1000
            },
            "messages": [
                {"role": "system", "text": INTRO_PROMPT},
                {"role": "user", "text": question}
            ]
        }

        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {IAM_TOKEN}"
        }

        url = "https://llm.api.cloud.yandex.net/foundationModels/v1/completion"
        logging.info(f"[{user_id}] Запрос: {question}")
        response = requests.post(url, headers=headers, json=prompt)

        if response.status_code != 200:
            error_msg = f"Ошибка YandexGPT: {response.status_code}, {response.text}"
            logging.error(error_msg)
            return f"Ошибка при обращении к YandexGPT: {response.text}"

        result = response.json()
        full_response = result["result"]["alternatives"][0]["message"]["text"].strip()

        # Выводим всё в консоль
        print("\n<скрыто>")
        print(full_response)
        print("</скрыто>\n")

        # Извлекаем финальный ответ
        if "[Финальный ответ]" in full_response:
            final_answer = full_response.split("[Финальный ответ]", 1)[1].strip()
        else:
            final_answer = "К сожалению, не удалось сформировать финальный ответ."

        return final_answer

    except Exception as e:
        logging.error(f"[{user_id}] Исключение: {e}")
        return f"Ошибка при обращении к Yandex GPT: {e}"

# 📊 Учёт токенов
token_usage = {}

# 🔁 Обработка сообщений
async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.message.from_user
    user_id = user.id
    user_name = user.first_name or user.username or "Пользователь"

    if user_id not in token_usage:
        token_usage[user_id] = {"total_tokens": 0, "name": user_name}

    question = update.message.text
    answer = get_yandexgpt_response(question, user_id, user_name)

    # Обновляем статистику
    tokens = count_tokens(answer)
    token_usage[user_id]["total_tokens"] += tokens

    await update.message.reply_text(answer)

# 👋 /start
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.message.from_user
    user_id = user.id
    user_name = user.first_name or user.username or "Пользователь"

    if user_id not in token_usage:
        token_usage[user_id] = {"total_tokens": 0, "name": user_name}

    greeting = f"Привет, {user_name}! Задайте вопрос по собеседованию, и я подготовлю ответ о Романе."
    await update.message.reply_text(greeting)

# 📊 /stats
async def stats(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.message.from_user.id
    stats = token_usage.get(user_id, {"total_tokens": 0})
    await update.message.reply_text(f"Вы использовали {stats['total_tokens']} токенов.")

# 🚀 Запуск бота
def main():
    TELEGRAM_BOT_TOKEN = "8138301537:AAGnXmIN2m0oEiqDLZa5PoRrYqXR7oI6UCk"
    if not TELEGRAM_BOT_TOKEN:
        raise ValueError("TELEGRAM_BOT_TOKEN не установлен")

    app = ApplicationBuilder().token(TELEGRAM_BOT_TOKEN).build()

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("stats", stats))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))

    logging.info("Бот запущен. Жду сообщений...")
    app.run_polling()

if __name__ == "__main__":
    main()