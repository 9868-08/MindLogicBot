FROM python:3.11-slim

WORKDIR /app

# Копируем только requirements.txt для установки зависимостей
COPY requirements.txt .

# Устанавливаем все необходимые библиотеки
RUN pip install --no-cache-dir -r requirements.txt

# Код НЕ копируем - он будет монтироваться через volumes
# Указываем команду запуска (файл будет называться bot.py внутри контейнера)
CMD ["python", "bot.py"]
