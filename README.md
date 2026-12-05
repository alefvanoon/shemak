# PGU food reservation client and Telegram bot

Python client for PGU's wallet, menus, reservation ledger, and one subsidized
reservation. The Telegram bot uses it to try each user's selected foods in
priority order. It does not cancel or replace an existing reservation.

## Install

```bash
python -m pip install -e .
```

## Use

The username/password flow uses the portal's normal identity challenge and
anti-forgery token. Supply secrets through your own input method; never commit
them or print them.

```python
import os
from getpass import getpass
from food_reserver import PGUClient

client = PGUClient()
client.login(os.environ["PGU_USERNAME"], getpass("PGU password: "))

print(client.wallet_balance())          # integer rial
print(client.this_week_food_list())     # one row per food and dining hall
print(client.next_week_food_list())
print(client.reserved_food_this_week()) # raw ledger records
print(client.reserved_food_next_week())
```

If the portal asks for a four-digit OTP, `login` raises `TwoFactorRequired`;
call `client.submit_otp(code)` while the challenge is still valid. If CAPTCHA
is enabled, sign in through your browser and import an existing session with
`client.login_with_cookie_header(os.environ["PGU_COOKIE_HEADER"])` or
`login_with_cookies({"cookie-name": "cookie-value"})`. A session cookie can
expire. For code that already holds a `requests.Session`, pass it as `session=`.
An HTML login redirect or HTTP 401/403 raises `AuthenticationError`.

`get_week(0)` and `get_week(1)` return the raw calendar, including each meal's
`FoodMenu` and `LastReserved`. `get_reserved_food(from_date, to_date)` accepts
inclusive Jalali dates such as `1405/09/14`. The flattened food list includes
`Price`, `Yarane`, `SubsidizedPrice`, `ShowPrice`, and meal state. The subsidized
price is `Price - Yarane`; it does not guarantee that the server will accept a
reservation. `MaxReserveCount` does not report remaining stock.

## Telegram bot

Create a bot with Telegram's BotFather and run it on a machine that can access
both `api.telegram.org` and `self.pgu.ac.ir`. Set the token and a persistent
Fernet encryption key as environment variables. Generate the key once and keep
it outside the project; changing it makes stored accounts unreadable.

```bash
python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())'
export FOOD_BOT_TOKEN='your-bot-token'
export FOOD_BOT_ENCRYPTION_KEY='the-generated-key'
export FOOD_BOT_DB="$HOME/food-bot.sqlite3"
food-reserver-bot
```

Optional `FOOD_BOT_RETRY_SECONDS` defaults to `600` (10 minutes). Run one bot
process at a time; it uses Telegram long polling and a local SQLite database.
The bot starts with no accounts and no enabled reservation jobs. It does not
run automatically just because you installed the package.

### Docker Compose

Copy the example configuration, add your Telegram token, and generate one
Fernet key. Keep the same key across container rebuilds and restarts.

```bash
cp .env.example .env
python -c 'import base64,secrets; print(base64.urlsafe_b64encode(secrets.token_bytes(32)).decode())'
# Put the printed key and your BotFather token in .env.
chmod 600 .env
docker compose up -d --build
docker compose logs -f bot
```

The named `bot_data` volume holds the encrypted account database, food
preferences, and Telegram update position. `docker compose down` stops the bot
and keeps its data. Do not use `down -v` unless you intend to erase that volume.
The service has no published ports; it polls Telegram and makes outbound PGU
requests. It runs as a non-root user with a read-only root filesystem. Keep
`.env` and the volume private, and run only one copy of this bot against a
Telegram token at a time.

Each person opens a **private** chat with the bot and uses:

1. `/account` to send their PGU username and password. If prompted, send the
   four-digit PGU code. The bot attempts to delete those messages immediately.
2. Select wanted foods separately with `/foods breakfast`, `/foods lunch`,
   and `/foods dinner`. Only foods selected for a meal are eligible for that
   meal; `/priority <meal>` changes that meal's order. In single-meal mode,
   `/foods` and `/priority` without an argument use the selected meal. In all
   mode, include the meal name. The catalog contains distinct foods seen in
   this and next week's menus and grows as new menus appear.
3. `/limit 350000` to set the largest **payable** price in rial for one meal.
4. `/week next` and `/meal lunch` are the defaults. Choose another single meal
   with `/meal breakfast` or `/meal dinner`, or opt in to all three with
   `/meal all`.
5. `/resume` to enable periodic bookings. `/pause` stops them, `/status` shows
   settings, and `/forget` removes the account and preferences from the bot DB.

The bot checks the ledger before each day/meal and tries that meal's wanted
foods in priority order. It checks the ledger again after a successful
submission. If a food's server capacity is exhausted, it can try the next
wanted food; if all fail it retries on the next interval. An unclear POST
outcome stops the current attempt and waits for a fresh ledger read. `/check`
runs an extra attempt only while the bot is enabled. Successful bookings are
sent to the user in Telegram.

`/meal all` can make up to three bookings per date: one breakfast, one lunch,
and one dinner. Configure each meal's wanted foods and priority before using
`/resume` if you want all three checked.

Telegram bot chats are not end-to-end encrypted. The bot encrypts credentials
at rest with the Fernet key; Telegram and the bot process still see them in
transit. Keep the bot token, key, and database private. The source does not
include any user's credentials.

The form action and fields were inspected on the live signed-out portal, and
the browser login succeeded. The Python credential and OTP exchanges, cookie
import, and reservation POST have only been tested with mocked responses. The
read endpoints were verified in an authenticated browser session; this
execution environment cannot connect to the portal directly from Python.
See [reservation-api.md](reservation-api.md) for the observed routes and response
contract.

## Tests

```bash
python -m unittest discover -s tests -v
```
