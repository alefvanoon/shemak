FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    FOOD_BOT_DB=/data/food-bot.sqlite3

WORKDIR /app

COPY pyproject.toml README.md ./
COPY food_reserver ./food_reserver

RUN python -m pip install --no-cache-dir . \
    && groupadd --system --gid 10001 bot \
    && useradd --system --uid 10001 --gid 10001 --home-dir /nonexistent bot \
    && mkdir -p /data \
    && chown bot:bot /data

USER 10001:10001
CMD ["food-reserver-bot"]
