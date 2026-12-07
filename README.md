# Shemak

Something to fill my shekam with better subsidized food.

## Configuration

Copy `.env.example` to `.env` and set the Telegram token and encryption key.
Set `FOOD_BOT_LOG_LEVEL` to `DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL`,
or `NOTSET`; it defaults to `INFO`. `DEBUG` includes application tracebacks
for diagnosing failures. Telegram API errors are logged without their
exception details to avoid exposing bot tokens on older aiogram releases.
