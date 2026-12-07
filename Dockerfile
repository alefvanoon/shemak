FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.13.13 /uv /uvx /bin/

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    FOOD_BOT_DB=/data/food-bot.sqlite3 \
    FOOD_BOT_LOG_LEVEL=INFO \
    PATH="/app/.venv/bin:$PATH"

WORKDIR /app

COPY pyproject.toml uv.lock ./
COPY food_reserver ./food_reserver

RUN uv sync --locked --no-dev --no-editable --no-cache \
    && groupadd --system --gid 10001 bot \
    && useradd --system --uid 10001 --gid 10001 --home-dir /nonexistent bot \
    && mkdir -p /data \
    && chown bot:bot /data

USER 10001:10001
CMD ["food-reserver-bot"]
