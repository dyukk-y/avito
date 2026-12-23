# Подходит для BotHost («Использовать собственный Dockerfile») и любого Docker-хостинга.
FROM python:3.13-slim-bookworm

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    CHROMIUM_PATH=/usr/bin/chromium \
    DATA_DIR=/app/data \
    TZ=Europe/Moscow

# Chromium — запасной способ загрузки, если Авито блокирует быстрые запросы.
# Системный пакет Debian: не нужно скачивать браузер Playwright. libatomic1 нужна его Node.js, в slim-образе её нет.
RUN apt-get update \
    && apt-get install -y --no-install-recommends chromium libatomic1 fonts-dejavu-core ca-certificates tzdata \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt

COPY . .
# /app/data — постоянный каталог (база SQLite). Подключите его как том, чтобы поиски переживали обновления.
RUN mkdir -p /app/data && chmod 777 /app/data \
    && python -m compileall -q avitobot main.py \
    && python -c "import avitobot.app; print('import ok')"
# Запасной браузер проверяем сразу. Не запустился — сборку не роняем: бот работает и на быстрых запросах.
RUN python -m avitobot.doctor || echo "ВНИМАНИЕ: запасной браузер не запустился, бот будет работать без него"

VOLUME ["/app/data"]
# Приложение: сервер включается, если хостинг задал PORT или DOMAIN
EXPOSE 3000
CMD ["python", "main.py"]
