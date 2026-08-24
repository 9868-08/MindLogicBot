import asyncio
import json
import logging
import os
import re
import time
import aiohttp
import jwt
from cryptography.hazmat.primitives import serialization
from telegram import Update
from telegram.constants import ChatAction
from telegram.ext import ApplicationBuilder, CommandHandler, MessageHandler, ContextTypes, filters

# ==============================================================================
# НАСТРОЙКА ЛОГИРОВАНИЯ
# ==============================================================================
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s"
)

# ==============================================================================
# КОНФИГУРАЦИЯ
# ==============================================================================
KEY_PATH = os.getenv("KEY_PATH", "dinky-service.key")
PROMPT_PATH = "prompt.txt"
COMMANDS_PATH = "commands.json"
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
FOLDER_ID = os.getenv("FOLDER_ID")

if not TELEGRAM_BOT_TOKEN:
    raise ValueError("Критическая ошибка: переменная окружения TELEGRAM_BOT_TOKEN не установлена.")
if not FOLDER_ID:
    raise ValueError("Критическая ошибка: переменная окружения FOLDER_ID не установлена.")

# ==============================================================================
# УПРАВЛЕНИЕ СОСТОЯНИЕМ (Контекст и статистика)
# ==============================================================================
user_sessions = {}

def get_or_create_session(user_id: int, user_name: str) -> dict:
    if user_id not in user_sessions:
        user_sessions[user_id] = {
            "name": user_name,
            "history": [],
            "total_tokens": 0
        }
    return user_sessions[user_id]

# ==============================================================================
# ЗАГРУЗКА ПРОМПТА
# ==============================================================================
def load_prompt() -> str:
    if not os.path.exists(PROMPT_PATH):
        logging.error(f"Файл промпта не найден: {PROMPT_PATH}")
        raise FileNotFoundError(f"Файл промпта не найден: {PROMPT_PATH}")
    try:
        with open(PROMPT_PATH, "r", encoding="utf-8") as f:
            return f.read().strip()
    except Exception as e:
        logging.error(f"Ошибка чтения промпта: {e}")
        raise

INTRO_PROMPT = load_prompt()

# ==============================================================================
# ЗАГРУЗКА КОМАНД
# ==============================================================================
def load_commands() -> dict:
    if not os.path.exists(COMMANDS_PATH):
        logging.error(f"Файл команд не найден: {COMMANDS_PATH}")
        return {}
    try:
        with open(COMMANDS_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception as e:
        logging.error(f"Ошибка чтения команд: {e}")
        return {}

COMMANDS = load_commands()

# ==============================================================================
# МЕНЕДЖЕР IAM-ТОКЕНА (Кэширование)
# ==============================================================================
class IAMTokenManager:
    def __init__(self, key_path: str):
        self.key_path = key_path
        self.token = None
        self.expires_at = 0

    async def get_token(self) -> str:
        if self.token and time.time() < self.expires_at - 600:
            return self.token
        
        logging.info("Получение нового IAM-токена...")
        try:
            with open(self.key_path, "r", encoding="utf-8") as f:
                sa_key = json.load(f)
            
            required_fields = ["id", "service_account_id", "private_key"]
            missing = [f for f in required_fields if f not in sa_key]
            if missing:
                raise ValueError(f"В ключе сервисного аккаунта отсутствуют поля: {missing}")
            
            private_key = serialization.load_pem_private_key(
                sa_key["private_key"].encode(),
                password=None,
            )
            
            now = int(time.time())
            payload = {
                "aud": "https://iam.api.cloud.yandex.net/iam/v1/tokens",
                "iss": sa_key["service_account_id"],
                "iat": now,
                "exp": now + 3600
            }
            
            headers = {"kid": sa_key["id"], "alg": "PS256", "typ": "JWT"}
            encoded_jwt = jwt.encode(payload, private_key, algorithm="PS256", headers=headers)
            
            async with aiohttp.ClientSession() as session:
                async with session.post(
                    "https://iam.api.cloud.yandex.net/iam/v1/tokens",
                    json={"jwt": encoded_jwt}
                ) as response:
                    if response.status != 200:
                        error_text = await response.text()
                        raise RuntimeError(f"Ошибка получения IAM_TOKEN: {response.status}, {error_text}")
                    
                    result = await response.json()
                    self.token = result["iamToken"]
                    self.expires_at = now + 3600
                    return self.token
        except Exception as e:
            logging.error(f"Критическая ошибка при получении IAM-токена: {e}")
            raise

iam_manager = IAMTokenManager(KEY_PATH)

# ==============================================================================
# ВЗАИМОДЕЙСТВИЕ С YANDEXGPT (Асинхронно)
# ==============================================================================
async def get_yandexgpt_response(question: str, user_id: int, command_context: str = None) -> str:
    session_data = get_or_create_session(user_id, "Unknown")
    
    # Если это команда, используем command_context вместо вопроса пользователя
    if command_context:
        actual_question = command_context
        # Не добавляем вопрос в историю для команд, но ответ добавим
    else:
        actual_question = question
        session_data["history"].append({"role": "user", "text": question})
    
    # Ограничиваем историю
    if len(session_data["history"]) > 10:
        session_data["history"] = session_data["history"][-10:]
    
    try:
        iam_token = await iam_manager.get_token()
        messages = [{"role": "system", "text": INTRO_PROMPT}] + session_data["history"]
        
        # Добавляем актуальный вопрос (от пользователя или команды)
        messages.append({"role": "user", "text": actual_question})
        
        payload = {
            "modelUri": f"gpt://{FOLDER_ID}/yandexgpt/latest",
            "completionOptions": {
                "temperature": 0.7,
                "maxTokens": 1000
            },
            "messages": messages
        }
        
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {iam_token}"
        }
        
        url = "https://llm.api.cloud.yandex.net/foundationModels/v1/completion"
        logging.info(f"[{user_id}] Отправка запроса к YandexGPT...")
        
        async with aiohttp.ClientSession() as session:
            async with session.post(url, headers=headers, json=payload) as response:
                if response.status != 200:
                    error_text = await response.text()
                    logging.error(f"[{user_id}] Ошибка YandexGPT: {response.status}, {error_text}")
                    return f"Ошибка при обращении к YandexGPT (код {response.status}). Попробуйте позже."
                
                result = await response.json()
                
                try:
                    full_response = result["result"]["alternatives"][0]["message"]["text"].strip()
                    usage = result["result"].get("usage", {})
                    
                    # ИСПРАВЛЕНИЕ: Явное приведение к int, так как API иногда отдает строки
                    input_tokens = int(usage.get("inputTextTokens", 0))
                    completion_tokens = int(usage.get("completionTokens", 0))
                    total_new_tokens = input_tokens + completion_tokens
                    
                    session_data["total_tokens"] += total_new_tokens
                except KeyError as e:
                    logging.error(f"[{user_id}] Неожиданный формат ответа от API: {result}. Ошибка ключа: {e}")
                    return "Произошла внутренняя ошибка при обработке ответа нейросети."
                except ValueError as e:
                    logging.error(f"[{user_id}] Ошибка преобразования типов токенов: {e}. Данные: {usage}")
                    total_new_tokens = 0
                
                logging.debug(f"[{user_id}] Полный ответ модели:\n{full_response}")
                
                # Парсинг финального ответа
                match = re.search(r'(?:\[?\s*Финальный ответ\s*\]?:?\s*)(.*)', full_response, re.IGNORECASE | re.DOTALL)
                if match:
                    final_answer = match.group(1).strip()
                else:
                    final_answer = full_response
                
                # Добавляем ответ в историю (для команд и обычных вопросов)
                session_data["history"].append({"role": "assistant", "text": final_answer})
                
                return final_answer
    except Exception as e:
        logging.error(f"[{user_id}] Исключение при запросе к YandexGPT: {e}")
        return "Произошла непредвиденная ошибка при связи с сервером. Попробуйте еще раз."

# ==============================================================================
# ОБРАБОТЧИКИ TELEGRAM
# ==============================================================================
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.message.from_user
    user_id = user.id
    user_name = user.first_name or user.username or "Пользователь"
    get_or_create_session(user_id, user_name)
    
    greeting = f"Привет, {user_name}! Я готов к собеседованию. Задавайте вопросы о Романе, и я постараюсь дать точный ответ."
    await update.message.reply_text(greeting)

async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.message.from_user
    user_id = user.id
    user_name = user.first_name or user.username or "Пользователь"
    get_or_create_session(user_id, user_name)
    
    await context.bot.send_chat_action(chat_id=update.effective_chat.id, action=ChatAction.TYPING)
    answer = await get_yandexgpt_response(update.message.text, user_id)
    await update.message.reply_text(answer)

async def stats(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.message.from_user.id
    session_data = get_or_create_session(user_id, "Unknown")
    total_tokens = session_data["total_tokens"]
    messages_count = len(session_data["history"]) // 2
    
    await update.message.reply_text(
        f"📊 Ваша статистика:\n"
        f"• Использовано токенов (вход + выход): {total_tokens}\n"
        f"• Сообщений в текущем диалоге: {messages_count}"
    )

async def clear_history(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.message.from_user.id
    if user_id in user_sessions:
        user_sessions[user_id]["history"] = []
        await update.message.reply_text("🧹 История диалога очищена. Мы начали новый разговор.")
    else:
        await update.message.reply_text("История уже пуста.")

# ==============================================================================
# ОБРАБОТЧИКИ КОМАНД МЕНЮ
# ==============================================================================
async def about(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.message.from_user.id
    user_name = update.message.from_user.first_name or update.message.from_user.username or "Пользователь"
    get_or_create_session(user_id, user_name)
    
    await context.bot.send_chat_action(chat_id=update.effective_chat.id, action=ChatAction.TYPING)
    
    command_data = COMMANDS.get("about", {})
    prompt = command_data.get("prompt", "Расскажи подробно о Романе")
    
    answer = await get_yandexgpt_response("", user_id, command_context=prompt)
    await update.message.reply_text(answer)

async def skills(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.message.from_user.id
    user_name = update.message.from_user.first_name or update.message.from_user.username or "Пользователь"
    get_or_create_session(user_id, user_name)
    
    await context.bot.send_chat_action(chat_id=update.effective_chat.id, action=ChatAction.TYPING)
    
    command_data = COMMANDS.get("skills", {})
    prompt = command_data.get("prompt", "Перечисли технические навыки Романа")
    
    answer = await get_yandexgpt_response("", user_id, command_context=prompt)
    await update.message.reply_text(answer)

async def projects(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.message.from_user.id
    user_name = update.message.from_user.first_name or update.message.from_user.username or "Пользователь"
    get_or_create_session(user_id, user_name)
    
    await context.bot.send_chat_action(chat_id=update.effective_chat.id, action=ChatAction.TYPING)
    
    command_data = COMMANDS.get("projects", {})
    prompt = command_data.get("prompt", "Расскажи о проектах Романа")
    
    answer = await get_yandexgpt_response("", user_id, command_context=prompt)
    await update.message.reply_text(answer)

async def salary(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.message.from_user.id
    user_name = update.message.from_user.first_name or update.message.from_user.username or "Пользователь"
    get_or_create_session(user_id, user_name)
    
    await context.bot.send_chat_action(chat_id=update.effective_chat.id, action=ChatAction.TYPING)
    
    command_data = COMMANDS.get("salary", {})
    prompt = command_data.get("prompt", "Расскажи об ожиданиях по зарплате Романа")
    
    answer = await get_yandexgpt_response("", user_id, command_context=prompt)
    await update.message.reply_text(answer)

async def availability(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.message.from_user.id
    user_name = update.message.from_user.first_name or update.message.from_user.username or "Пользователь"
    get_or_create_session(user_id, user_name)
    
    await context.bot.send_chat_action(chat_id=update.effective_chat.id, action=ChatAction.TYPING)
    
    command_data = COMMANDS.get("availability", {})
    prompt = command_data.get("prompt", "Расскажи о доступности Романа для работы")
    
    answer = await get_yandexgpt_response("", user_id, command_context=prompt)
    await update.message.reply_text(answer)

async def experience(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.message.from_user.id
    user_name = update.message.from_user.first_name or update.message.from_user.username or "Пользователь"
    get_or_create_session(user_id, user_name)
    
    await context.bot.send_chat_action(chat_id=update.effective_chat.id, action=ChatAction.TYPING)
    
    command_data = COMMANDS.get("experience", {})
    prompt = command_data.get("prompt", "Расскажи о профессиональном опыте Романа")
    
    answer = await get_yandexgpt_response("", user_id, command_context=prompt)
    await update.message.reply_text(answer)

async def contact(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.message.from_user.id
    user_name = update.message.from_user.first_name or update.message.from_user.username or "Пользователь"
    get_or_create_session(user_id, user_name)
    
    await context.bot.send_chat_action(chat_id=update.effective_chat.id, action=ChatAction.TYPING)
    
    command_data = COMMANDS.get("contact", {})
    prompt = command_data.get("prompt", "Предоставь контактные данные Романа")
    
    answer = await get_yandexgpt_response("", user_id, command_context=prompt)
    await update.message.reply_text(answer)

async def summary(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.message.from_user.id
    user_name = update.message.from_user.first_name or update.message.from_user.username or "Пользователь"
    get_or_create_session(user_id, user_name)
    
    await context.bot.send_chat_action(chat_id=update.effective_chat.id, action=ChatAction.TYPING)
    
    command_data = COMMANDS.get("summary", {})
    prompt = command_data.get("prompt", "Дай краткое профессиональное резюме Романа")
    
    answer = await get_yandexgpt_response("", user_id, command_context=prompt)
    await update.message.reply_text(answer)

async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    help_text = (
        "📋 **Доступные команды:**\n\n"
        "/start - Начать разговор\n"
        "/about - Обо мне\n"
        "/skills - Мои навыки\n"
        "/projects - Проекты\n"
        "/salary - Зарплата\n"
        "/availability - Где и как работаю\n"
        "/experience - Опыт работы\n"
        "/summary - Краткое резюме\n"
        "/contact - Контакты\n"
        "/stats - Статистика использования\n"
        "/clear - Очистить историю\n"
        "/help - Эта справка\n\n"
        "Вы также можете задать любой вопрос о Романе в свободной форме."
    )
    await update.message.reply_text(help_text)

# ==============================================================================
# ЗАПУСК
# ==============================================================================
def main():
    logging.info("Инициализация бота...")
    app = ApplicationBuilder().token(TELEGRAM_BOT_TOKEN).build()
    
    # Основные команды
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("stats", stats))
    app.add_handler(CommandHandler("clear", clear_history))
    app.add_handler(CommandHandler("help", help_cmd))
    
    # Команды меню
    app.add_handler(CommandHandler("about", about))
    app.add_handler(CommandHandler("skills", skills))
    app.add_handler(CommandHandler("projects", projects))
    app.add_handler(CommandHandler("salary", salary))
    app.add_handler(CommandHandler("availability", availability))
    app.add_handler(CommandHandler("experience", experience))
    app.add_handler(CommandHandler("contact", contact))
    app.add_handler(CommandHandler("summary", summary))
    
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))
    
    logging.info("✅ Бот успешно запущен и ожидает сообщения.")
    app.run_polling(drop_pending_updates=True)

if __name__ == "__main__":
    main()
