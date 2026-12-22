# Подходит для BotHost («Использовать собственный Dockerfile») и любого Docker-хостинга.
FROM python:3.13-slim-bookworm

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    CHROMIUM_PATH=/usr/bin/chromium \
    DATA_DIR=/app/data \
    TZ=Europe/Moscow

# Chromium — запасной способ загрузки, если Авито блокирует быстрые запросы.
# Системный пакет Debian: не нужно скачивать браузер Playwright.
RUN apt-get update \
    && apt-get install -y --no-install-recommends chromium fonts-dejavu-core ca-certificates tzdata \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt

COPY . .
# /app/data — постоянный каталог (база SQLite). Подключите его как том, чтобы поиски переживали обновления.
RUN mkdir -p /app/data && chmod 777 /app/data \
    && python -c "import avitobot.app; print('import ok')"

VOLUME ["/app/data"]
# Приложение: сервер включается, если хостинг задал PORT или DOMAIN
EXPOSE 3000
CMD ["python", "main.py"]
