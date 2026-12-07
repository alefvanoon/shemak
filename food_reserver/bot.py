"""Private-chat Telegram bot for preference-based PGU reservations."""

from __future__ import annotations

import asyncio
import logging
import os
import sqlite3
from collections import deque
from pathlib import Path
from typing import Any, Callable

from aiogram import Bot, Dispatcher
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)
import requests
from cryptography.fernet import Fernet, InvalidToken

from .client import (
    AuthenticationError,
    PGUClient,
    PGUError,
    ReservationUncertain,
    TwoFactorRequired,
)

LOG = logging.getLogger(__name__)


class BotStore:
    def __init__(self, path: str, encryption_key: str) -> None:
        self.cipher = Fernet(encryption_key.encode())
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        os.chmod(path, 0o600)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS users (
                chat_id INTEGER PRIMARY KEY, username BLOB, password BLOB,
                paused INTEGER NOT NULL DEFAULT 1,
                max_price INTEGER NOT NULL DEFAULT 0,
                week_offset INTEGER NOT NULL DEFAULT 1,
                meal_id INTEGER NOT NULL DEFAULT 2,
                last_error TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS foods (
                food_id INTEGER PRIMARY KEY, name TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS preferences (
                chat_id INTEGER NOT NULL, meal_id INTEGER NOT NULL,
                food_id INTEGER NOT NULL,
                priority INTEGER NOT NULL,
                PRIMARY KEY (chat_id, meal_id, food_id)
            );
            CREATE TABLE IF NOT EXISTS metadata (
                key TEXT PRIMARY KEY, value TEXT NOT NULL
            );
        """)
        self._migrate_preferences()
        self.db.commit()

    def _migrate_preferences(self) -> None:
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            columns = {
                row["name"]
                for row in self.db.execute("PRAGMA table_info(preferences)")
            }
            if "meal_id" in columns:
                return
            self.db.execute(
                "ALTER TABLE preferences RENAME TO preferences_legacy"
            )
            self.db.execute("""
                CREATE TABLE preferences (
                    chat_id INTEGER NOT NULL, meal_id INTEGER NOT NULL,
                    food_id INTEGER NOT NULL, priority INTEGER NOT NULL,
                    PRIMARY KEY (chat_id, meal_id, food_id)
                )
            """)
            self.db.execute("""
                INSERT INTO preferences(chat_id, meal_id, food_id, priority)
                SELECT legacy.chat_id, COALESCE(users.meal_id, 2),
                       legacy.food_id, legacy.priority
                FROM preferences_legacy AS legacy
                LEFT JOIN users ON users.chat_id=legacy.chat_id
            """)
            self.db.execute("DROP TABLE preferences_legacy")

    def ensure(self, chat: int) -> None:
        with self.db:
            self.db.execute(
                "INSERT OR IGNORE INTO users(chat_id) VALUES (?)", (chat,)
            )

    def account(self, chat: int) -> tuple[str, str] | None:
        row = self.db.execute(
            "SELECT username,password FROM users WHERE chat_id=?", (chat,)
        ).fetchone()
        if not row or not row["username"] or not row["password"]:
            return None
        try:
            return (
                self.cipher.decrypt(row["username"]).decode(),
                self.cipher.decrypt(row["password"]).decode(),
            )
        except InvalidToken as exc:
            raise RuntimeError(
                "credential encryption key does not match the database"
            ) from exc

    def save_account(self, chat: int, username: str, password: str) -> None:
        self.ensure(chat)
        with self.db:
            self.db.execute(
                "UPDATE users SET username=?,password=?,paused=1,"
                "last_error='' WHERE chat_id=?",
                (
                    self.cipher.encrypt(username.encode()),
                    self.cipher.encrypt(password.encode()),
                    chat,
                ),
            )

    def setting(self, chat: int, **values: Any) -> None:
        allowed = {
            "paused",
            "max_price",
            "week_offset",
            "meal_id",
            "last_error",
        }
        if not values.keys() <= allowed:
            raise ValueError("unsupported setting")
        self.ensure(chat)
        with self.db:
            self.db.execute(
                "UPDATE users SET "
                + ",".join(f"{key}=?" for key in values)
                + " WHERE chat_id=?",
                (*values.values(), chat),
            )

    def user(self, chat: int) -> sqlite3.Row:
        self.ensure(chat)
        return self.db.execute(
            "SELECT * FROM users WHERE chat_id=?", (chat,)
        ).fetchone()

    def active_users(self) -> list[int]:
        return [
            r[0]
            for r in self.db.execute(
                "SELECT chat_id FROM users WHERE paused=0 "
                "AND username IS NOT NULL AND password IS NOT NULL"
            )
        ]

    def catalog(self, days: list[dict[str, Any]]) -> None:
        with self.db:
            for day in days:
                for meal in day.get("Meals", []):
                    for food in meal.get("FoodMenu", []):
                        if isinstance(food.get("FoodId"), int) and food.get(
                            "FoodName"
                        ):
                            self.db.execute(
                                "INSERT INTO foods(food_id,name) VALUES (?,?) "
                                "ON CONFLICT(food_id) DO UPDATE "
                                "SET name=excluded.name",
                                (food["FoodId"], food["FoodName"]),
                            )

    def foods(self) -> list[sqlite3.Row]:
        return list(
            self.db.execute(
                "SELECT food_id,name FROM foods ORDER BY name,food_id"
            )
        )

    def preferences(
        self, chat: int, meal_id: int | None = None
    ) -> list[sqlite3.Row]:
        if meal_id is None:
            meal_id = self.user(chat)["meal_id"]
        return list(
            self.db.execute(
                "SELECT p.food_id,f.name FROM preferences p "
                "JOIN foods f ON f.food_id=p.food_id "
                "WHERE p.chat_id=? AND p.meal_id=? "
                "ORDER BY p.priority,p.food_id",
                (chat, meal_id),
            )
        )

    def has_preferences(self, chat: int) -> bool:
        return (
            self.db.execute(
                "SELECT 1 FROM preferences WHERE chat_id=? LIMIT 1", (chat,)
            ).fetchone()
            is not None
        )

    def _selected_meal(self, chat: int) -> int:
        meal_id = self.user(chat)["meal_id"]
        if meal_id not in (1, 2, 3):
            raise ValueError(
                "a meal must be specified when checking all meals"
            )
        return meal_id

    def toggle(
        self, chat: int, meal_id: int, food_id: int | None = None
    ) -> None:
        if food_id is None:
            food_id = meal_id
            meal_id = self._selected_meal(chat)
        if not self.db.execute(
            "SELECT 1 FROM foods WHERE food_id=?", (food_id,)
        ).fetchone():
            return
        with self.db:
            if self.db.execute(
                "SELECT 1 FROM preferences WHERE chat_id=? "
                "AND meal_id=? AND food_id=?",
                (chat, meal_id, food_id),
            ).fetchone():
                self.db.execute(
                    "DELETE FROM preferences WHERE chat_id=? "
                    "AND meal_id=? AND food_id=?",
                    (chat, meal_id, food_id),
                )
            else:
                row = self.db.execute(
                    "SELECT COALESCE(MAX(priority),0)+1 FROM preferences "
                    "WHERE chat_id=? AND meal_id=?",
                    (chat, meal_id),
                ).fetchone()
                self.db.execute(
                    "INSERT INTO preferences VALUES (?,?,?,?)",
                    (chat, meal_id, food_id, row[0]),
                )

    def move(
        self,
        chat: int,
        meal_id: int,
        food_id: int,
        direction: int | None = None,
    ) -> None:
        if direction is None:
            direction = food_id
            food_id = meal_id
            meal_id = self._selected_meal(chat)
        ranks = [
            r[0]
            for r in self.db.execute(
                "SELECT food_id FROM preferences WHERE chat_id=? "
                "AND meal_id=? ORDER BY priority,food_id",
                (chat, meal_id),
            )
        ]
        if food_id not in ranks:
            return
        index = ranks.index(food_id)
        other = index + direction
        if not 0 <= other < len(ranks):
            return
        ranks[index], ranks[other] = ranks[other], ranks[index]
        with self.db:
            for position, fid in enumerate(ranks, 1):
                self.db.execute(
                    "UPDATE preferences SET priority=? WHERE chat_id=? "
                    "AND meal_id=? AND food_id=?",
                    (position, chat, meal_id, fid),
                )

    def forget(self, chat: int) -> None:
        with self.db:
            self.db.execute("DELETE FROM preferences WHERE chat_id=?", (chat,))
            self.db.execute("DELETE FROM users WHERE chat_id=?", (chat,))


class AiogramTelegram:
    """Queue synchronous bot actions for delivery through aiogram's async
    Bot API.
    """

    def __init__(self, token: str) -> None:
        self.token = token
        self.actions: deque[
            tuple[str, dict[str, Any], Callable[[], None] | None]
        ] = deque()
        self.predeleted_messages: set[tuple[int, int]] = set()
        self.preanswered_callbacks: set[str] = set()

    def call(self, method: str, **params: Any) -> None:
        if method == "deleteMessage":
            key = (params["chat_id"], params["message_id"])
            if key in self.predeleted_messages:
                self.predeleted_messages.remove(key)
                return
        if method == "answerCallbackQuery":
            callback_id = params["callback_query_id"]
            if callback_id in self.preanswered_callbacks:
                self.preanswered_callbacks.remove(callback_id)
                return
        if method not in ("deleteMessage", "answerCallbackQuery"):
            raise ValueError(f"unsupported Telegram method: {method}")
        self.actions.append((method, params, None))

    def send(
        self,
        chat: int,
        text: str,
        keyboard: list[list[dict[str, str]]] | None = None,
    ) -> None:
        params: dict[str, Any] = {"chat_id": chat, "text": text}
        if keyboard is not None:
            params["reply_markup"] = keyboard
        self.actions.append(("sendMessage", params, None))

    def send_after(
        self, chat: int, text: str, on_success: Callable[[], None]
    ) -> None:
        self.actions.append(
            ("sendMessage", {"chat_id": chat, "text": text}, on_success)
        )

    async def delete_before_handling(
        self, bot: Bot, chat: int, message_id: int
    ) -> None:
        try:
            await bot.delete_message(chat_id=chat, message_id=message_id)
        except Exception:
            LOG.warning(
                "Could not delete a credential message for chat %s", chat
            )
        self.predeleted_messages.add((chat, message_id))

    async def answer_before_handling(self, bot: Bot, callback_id: str) -> None:
        await bot.answer_callback_query(callback_query_id=callback_id)
        self.preanswered_callbacks.add(callback_id)

    async def flush(self, bot: Bot) -> None:
        pending: list[
            tuple[str, dict[str, Any], Callable[[], None] | None]
        ] = []
        while self.actions:
            action = self.actions.popleft()
            method, params, on_success = action
            try:
                if method == "sendMessage":
                    send_params = dict(params)
                    markup = send_params.get("reply_markup")
                    if markup is not None:
                        send_params["reply_markup"] = InlineKeyboardMarkup(
                            inline_keyboard=[
                                [
                                    InlineKeyboardButton(**button)
                                    for button in row
                                ]
                                for row in markup
                            ]
                        )
                    await bot.send_message(**send_params)
                elif method == "deleteMessage":
                    await bot.delete_message(**params)
                elif method == "answerCallbackQuery":
                    await bot.answer_callback_query(**params)
            except Exception as exc:
                pending.append(action)
                LOG.warning(
                    "Telegram %s failed for chat %s (%s); retaining it "
                    "for retry",
                    method,
                    params.get("chat_id", "unknown"),
                    type(exc).__name__,
                )
                continue
            if on_success is not None:
                try:
                    on_success()
                except Exception as exc:
                    LOG.error(
                        "Could not record Telegram delivery state (%s)",
                        type(exc).__name__,
                    )
        self.actions.extendleft(reversed(pending))


class ReservationBot:
    MEALS = {"breakfast": 1, "lunch": 2, "dinner": 3}
    MEAL_NAMES = {value: key for key, value in MEALS.items()}

    def __init__(
        self,
        store: BotStore,
        telegram: AiogramTelegram,
        retry_seconds: int = 600,
    ) -> None:
        self.store, self.telegram = store, telegram
        self.retry_seconds = retry_seconds
        self.stage: dict[int, str] = {}
        self.pending: dict[int, tuple[str, str, PGUClient]] = {}
        self.clients: dict[int, PGUClient] = {}
        self._pending_alerts: set[tuple[int, str]] = set()
        self._action_lock = asyncio.Lock()

    def _delete(self, chat: int, message_id: int) -> None:
        try:
            self.telegram.call(
                "deleteMessage", chat_id=chat, message_id=message_id
            )
        except Exception:
            LOG.warning(
                "Could not delete a credential message for chat %s", chat
            )

    def _client(self, chat: int) -> PGUClient:
        if chat in self.clients:
            return self.clients[chat]
        account = self.store.account(chat)
        if not account:
            raise AuthenticationError("set an account with /account")
        client = PGUClient()
        try:
            client.login(*account)
        except TwoFactorRequired:
            self.pending[chat] = (account[0], account[1], client)
            self.stage[chat] = "otp"
            raise
        self.clients[chat] = client
        return client

    def _finish_account(
        self, chat: int, username: str, password: str, client: PGUClient
    ) -> None:
        self.store.save_account(chat, username, password)
        self.clients[chat] = client
        self.pending.pop(chat, None)
        self.stage.pop(chat, None)
        self.refresh_catalog(chat)
        self.telegram.send(
            chat,
            "Account connected. Choose wanted foods per meal with "
            "/foods breakfast|lunch|dinner, set /limit, then /resume.",
        )

    def refresh_catalog(self, chat: int) -> None:
        client = self._client(chat)
        self.store.catalog(client.get_week(0))
        self.store.catalog(client.get_week(1))

    def foods_page(self, chat: int, meal_id: int, page: int = 0) -> None:
        foods = self.store.foods()
        meal_name = self.MEAL_NAMES[meal_id]
        chosen = {
            r["food_id"]: i + 1
            for i, r in enumerate(self.store.preferences(chat, meal_id))
        }
        last_page = max(0, (len(foods) - 1) // 8)
        page = min(max(page, 0), last_page)
        start = page * 8
        end = start + 8
        rows = foods[start:end]
        if not foods:
            self.telegram.send(
                chat,
                "No food has been seen yet. Connect an account with /account.",
            )
            return
        keyboard = [
            [
                {
                    "text": f"{chosen.get(r['food_id'], '○')}. "
                    f"{r['name'][:43]}",
                    "callback_data": f"t:{meal_id}:{r['food_id']}:{page}",
                }
            ]
            for r in rows
        ]
        previous_page = max(0, page - 1)
        next_page = min(last_page, page + 1)
        keyboard.append(
            [
                {
                    "text": "◀",
                    "callback_data": f"p:{meal_id}:{previous_page}",
                },
                {
                    "text": f"{page + 1}/{last_page + 1}",
                    "callback_data": "noop",
                },
                {
                    "text": "▶",
                    "callback_data": f"p:{meal_id}:{next_page}",
                },
            ]
        )
        self.telegram.send(
            chat,
            f"Tap only foods you want for {meal_name}. "
            "Selected foods are tried in priority order.\n"
            "Unselected foods will never be reserved. "
            f"Use /priority {meal_name} to reorder.",
            keyboard,
        )

    def priority_page(self, chat: int, meal_id: int) -> None:
        meal_name = self.MEAL_NAMES[meal_id]
        chosen = self.store.preferences(chat, meal_id)
        if not chosen:
            self.telegram.send(
                chat,
                f"No wanted foods selected for {meal_name}. "
                f"Use /foods {meal_name}.",
            )
            return
        keyboard = [
            [
                {"text": "↑", "callback_data": f"u:{meal_id}:{r['food_id']}"},
                {"text": f"{i+1}. {r['name'][:38]}", "callback_data": "noop"},
                {"text": "↓", "callback_data": f"d:{meal_id}:{r['food_id']}"},
            ]
            for i, r in enumerate(chosen)
        ]
        self.telegram.send(
            chat,
            f"First available wanted food wins for {meal_name}.",
            keyboard,
        )

    def _command_meal(self, chat: int, arg: str, command: str) -> int | None:
        if arg:
            meal_id = self.MEALS.get(arg)
            if meal_id is None:
                self.telegram.send(
                    chat,
                    f"Use {command} breakfast, {command} lunch, "
                    f"or {command} dinner.",
                )
                return None
            return meal_id
        meal_id = self.store.user(chat)["meal_id"]
        if meal_id in self.MEAL_NAMES:
            return meal_id
        self.telegram.send(
            chat,
            f"Choose a meal: {command} breakfast, {command} lunch, "
            f"or {command} dinner.",
        )
        return None

    def handle(self, update: dict[str, Any]) -> None:
        """Compatibility entry point for callers with raw Telegram update
        dictionaries.
        """
        if "callback_query" in update:
            query = update["callback_query"]
            chat_obj = query.get("message", {}).get("chat", {})
            if chat_obj.get("type") != "private":
                return
            self._handle_callback(
                chat_obj["id"], query["id"], query.get("data", "")
            )
            return
        message = update.get("message", {})
        chat_obj = message.get("chat", {})
        if chat_obj.get("type") != "private":
            return
        self._handle_message(
            chat_obj["id"],
            message["message_id"],
            message.get("text", "").strip(),
        )

    def handle_message(self, message: Message) -> None:
        if message.chat.type == "private":
            self._handle_message(
                message.chat.id,
                message.message_id,
                message.text.strip() if message.text else "",
            )

    def handle_callback(self, query: CallbackQuery) -> None:
        if query.message is not None and query.message.chat.type == "private":
            self._handle_callback(
                query.message.chat.id, query.id, query.data or ""
            )

    def _handle_callback(self, chat: int, query_id: str, value: str) -> None:
        self.telegram.call("answerCallbackQuery", callback_query_id=query_id)
        parts = value.split(":")
        kind = parts[0]
        expected_lengths = {"t": 4, "p": 3, "u": 3, "d": 3}
        if kind in expected_lengths and len(parts) != expected_lengths[kind]:
            self.telegram.send(
                chat,
                "That menu is outdated. Reopen it with /foods <meal> "
                "or /priority <meal>.",
            )
            return
        try:
            if kind == "t":
                meal_id, food_id, page = map(int, parts[1:])
                if meal_id not in self.MEAL_NAMES:
                    return
                self.store.toggle(chat, meal_id, food_id)
                self.foods_page(chat, meal_id, page)
            elif kind == "p":
                meal_id, page = map(int, parts[1:])
                if meal_id not in self.MEAL_NAMES:
                    return
                self.foods_page(chat, meal_id, page)
            elif kind in ("u", "d"):
                meal_id, food_id = map(int, parts[1:])
                if meal_id not in self.MEAL_NAMES:
                    return
                self.store.move(
                    chat, meal_id, food_id, -1 if kind == "u" else 1
                )
                self.priority_page(chat, meal_id)
        except (ValueError, IndexError):
            pass

    def _handle_message(self, chat: int, mid: int, text: str) -> None:
        self.store.ensure(chat)
        stage = self.stage.get(chat)
        if stage in ("username", "password", "otp") and not text.startswith(
            "/cancel"
        ):
            self._delete(chat, mid)
            if stage == "username":
                self.stage[chat] = "password"
                self.pending[chat] = (text, "", PGUClient())
                self.telegram.send(
                    chat,
                    "Send your PGU password. I will try to delete that "
                    "message immediately.",
                )
            elif stage == "password":
                username, _, client = self.pending[chat]
                try:
                    client.login(username, text)
                except TwoFactorRequired:
                    self.pending[chat] = (username, text, client)
                    self.stage[chat] = "otp"
                    self.telegram.send(
                        chat, "Send the four-digit login code from PGU."
                    )
                except PGUError as exc:
                    self.stage.pop(chat, None)
                    self.pending.pop(chat, None)
                    cause = exc.__cause__
                    cause_type = (
                        type(cause).__name__
                        if cause is not None
                        else "unknown"
                    )
                    if (
                        isinstance(exc, AuthenticationError)
                        and str(exc) == "identity GET failed"
                    ):
                        LOG.warning(
                            "PGU login challenge request failed (%s)",
                            cause_type,
                        )
                        self.telegram.send(
                            chat,
                            "PGU couldn't start the login challenge. "
                            "Your password was not sent. "
                            "Wait a bit, then try /account again.",
                        )
                    elif (
                        isinstance(exc, AuthenticationError)
                        and str(exc) == "identity POST failed"
                    ):
                        LOG.warning(
                            "PGU login submission failed (%s)", cause_type
                        )
                        self.telegram.send(
                            chat,
                            "PGU connection failed during sign-in. "
                            "Please try /account again; "
                            "the login request may have reached PGU.",
                        )
                    else:
                        LOG.warning(
                            "PGU account login failed (%s)", type(exc).__name__
                        )
                        self.telegram.send(
                            chat, "Login failed. Use /account to try again."
                        )
                else:
                    self._finish_account(chat, username, text, client)
            else:
                username, password, client = self.pending[chat]
                try:
                    client.submit_otp(text)
                except TwoFactorRequired:
                    self.telegram.send(
                        chat,
                        "Code rejected or expired. "
                        "Use /account to start again.",
                    )
                    self.stage.pop(chat, None)
                    self.pending.pop(chat, None)
                except (PGUError, ValueError):
                    self.telegram.send(
                        chat, "Code failed. Use /account to start again."
                    )
                    self.stage.pop(chat, None)
                    self.pending.pop(chat, None)
                else:
                    self._finish_account(chat, username, password, client)
            return
        command, *args = text.split(maxsplit=1)
        command = command.split("@")[0].lower()
        arg = args[0].strip().lower() if args else ""
        if command in ("/start", "/help"):
            self.telegram.send(
                chat,
                "Shemak! If you know, you know.\n/account: connect PGU\n"
                "/foods breakfast|lunch|dinner: select wanted foods\n"
                "/priority breakfast|lunch|dinner: change order\n"
                "/limit 350000: max rial per meal\n/week next|current\n"
                "/meal breakfast|lunch|dinner|all\n"
                "/resume, /pause, /check, /status, /forget, /cancel",
            )
        elif command == "/account":
            self.store.setting(chat, paused=1)
            self.stage[chat] = "username"
            self.telegram.send(
                chat,
                "Send your PGU username. Telegram bot chats are not "
                "end-to-end encrypted; "
                "the credentials will be encrypted in the bot database.",
            )
        elif command == "/cancel":
            self.stage.pop(chat, None)
            self.pending.pop(chat, None)
            self.telegram.send(chat, "Account entry cancelled.")
        elif command == "/foods":
            meal_id = self._command_meal(chat, arg, "/foods")
            if meal_id is not None:
                if self.store.account(chat):
                    self.refresh_catalog(chat)
                self.foods_page(chat, meal_id)
        elif command == "/priority":
            meal_id = self._command_meal(chat, arg, "/priority")
            if meal_id is not None:
                self.priority_page(chat, meal_id)
        elif command == "/limit":
            if not arg.isdecimal() or int(arg) <= 0:
                self.telegram.send(chat, "Use /limit 350000 (rial per meal).")
            else:
                self.store.setting(chat, max_price=int(arg))
                self.telegram.send(
                    chat, f"Max payable price: {int(arg):,} rial per meal."
                )
        elif command == "/week":
            if arg in ("next", "current"):
                self.store.setting(chat, week_offset=1 if arg == "next" else 0)
                self.telegram.send(chat, f"Target week: {arg}.")
            else:
                self.telegram.send(chat, "Use /week next or /week current.")
        elif command == "/meal":
            mapping = {**self.MEALS, "all": 0}
            if arg in mapping:
                self.store.setting(chat, meal_id=mapping[arg])
                self.telegram.send(
                    chat,
                    (
                        f"Target meals: {arg}."
                        if arg == "all"
                        else f"Target meal: {arg}."
                    ),
                )
            else:
                self.telegram.send(
                    chat,
                    "Use /meal breakfast, /meal lunch, /meal dinner, "
                    "or /meal all.",
                )
        elif command == "/resume":
            user = self.store.user(chat)
            has_selected_preferences = (
                self.store.has_preferences(chat)
                if user["meal_id"] == 0
                else bool(self.store.preferences(chat, user["meal_id"]))
            )
            if (
                not self.store.account(chat)
                or not has_selected_preferences
                or user["max_price"] <= 0
            ):
                self.telegram.send(
                    chat,
                    "Set /account, select wanted foods with /foods <meal>, "
                    "and set /limit first.",
                )
            else:
                self.store.setting(chat, paused=0)
                self.telegram.send(
                    chat,
                    "Automatic reservations enabled. I will retry every "
                    f"{self.retry_seconds // 60} minutes and notify you "
                    "of confirmed bookings.",
                )
        elif command == "/pause":
            self.store.setting(chat, paused=1)
            self.telegram.send(chat, "Automatic reservations paused.")
        elif command == "/forget":
            self.store.forget(chat)
            self.clients.pop(chat, None)
            self.pending.pop(chat, None)
            self.stage.pop(chat, None)
            self.telegram.send(
                chat,
                "Account and food preferences removed from the bot database.",
            )
        elif command == "/status":
            user = self.store.user(chat)
            meal = (
                "all"
                if user["meal_id"] == 0
                else self.MEAL_NAMES.get(user["meal_id"], "unknown")
            )
            wanted_count = (
                sum(
                    len(self.store.preferences(chat, meal_id))
                    for meal_id in self.MEAL_NAMES
                )
                if user["meal_id"] == 0
                else len(self.store.preferences(chat, user["meal_id"]))
            )
            self.telegram.send(
                chat,
                f"Account: "
                f"{'connected' if self.store.account(chat) else 'missing'}\n"
                f"Automatic: {'paused' if user['paused'] else 'on'}\n"
                f"Week: {'next' if user['week_offset'] else 'current'}; "
                f"meal: {meal}\n"
                f"Wanted foods: {wanted_count}\n"
                f"Max: {user['max_price']:,} rial",
            )
        elif command == "/check":
            if self.store.user(chat)["paused"]:
                self.telegram.send(
                    chat,
                    "Automatic reservations are paused. "
                    "Use /resume to enable bookings.",
                )
            else:
                self.check_user(chat)
                self.telegram.send(
                    chat,
                    "Reservation attempt completed. "
                    "Any confirmed booking was sent above.",
                )

    def check_user(self, chat: int) -> None:
        user = self.store.user(chat)
        meal_ids = (
            list(self.MEAL_NAMES)
            if user["meal_id"] == 0
            else [user["meal_id"]]
        )
        preferences = {
            meal_id: [
                row["food_id"] for row in self.store.preferences(chat, meal_id)
            ]
            for meal_id in meal_ids
            if meal_id in self.MEAL_NAMES
        }
        if not any(preferences.values()) or user["max_price"] <= 0:
            return
        try:
            client = self._client(chat)
            week = client.get_week(user["week_offset"])
            self.store.catalog(week)
            if not week:
                return
            ledger = client.get_reserved_food(
                week[0]["DayDate"], week[-1]["DayDate"]
            )
            for day in week:
                for meal in day["Meals"]:
                    meal_id = meal.get("MealId")
                    favorites = preferences.get(meal_id, [])
                    if not favorites or meal.get("MealState") != 0:
                        continue
                    date = day["DayDate"]
                    if meal.get("LastReserved") or any(
                        r.get("Date") == date
                        and r.get("MealID") == meal_id
                        and r.get("State") in (1, 2)
                        and not r.get("IsDeleted")
                        for r in ledger
                    ):
                        continue
                    for food_id in favorites:
                        food = next(
                            (
                                f
                                for f in meal.get("FoodMenu", [])
                                if f.get("FoodId") == food_id
                            ),
                            None,
                        )
                        if not food:
                            continue
                        halls = sorted(
                            food.get("SelfMenu", []),
                            key=lambda h: h.get("Price", 10**18)
                            - h.get("Yarane", 0),
                        )
                        for hall in halls:
                            payable = hall.get("Price", 10**18) - hall.get(
                                "Yarane", 0
                            )
                            if payable < 0 or payable > user["max_price"]:
                                continue
                            try:
                                result = client.reserve_food(
                                    date,
                                    meal_id,
                                    food_id,
                                    hall["SelfId"],
                                    max_price_riyal=user["max_price"],
                                    week=user["week_offset"],
                                )
                            except ReservationUncertain:
                                raise
                            except PGUError:
                                continue
                            if result.get("StateCode") == 0:
                                self.telegram.send(
                                    chat,
                                    f"Confirmed: {date} {meal['MealName']} — "
                                    f"{food['FoodName']} at "
                                    f"{hall['SelfName']} ({payable:,} rial).",
                                )
                                ledger.append(
                                    {
                                        "Date": date,
                                        "MealID": meal_id,
                                        "State": 2,
                                    }
                                )
                                break
                            # The server rejected it. Recheck before
                            # another choice.
                            fresh = client.get_reserved_food(date, date)
                            if any(
                                r.get("MealID") == meal_id
                                and r.get("State") in (1, 2)
                                and not r.get("IsDeleted")
                                for r in fresh
                            ):
                                ledger.extend(fresh)
                                break
                        if any(
                            r.get("Date") == date
                            and r.get("MealID") == meal_id
                            and r.get("State") in (1, 2)
                            for r in ledger
                        ):
                            break
            self.store.setting(chat, last_error="")
        except TwoFactorRequired:
            self._alert(
                chat,
                "PGU requires a login code. "
                "Send the code in this private chat.",
            )
        except (PGUError, requests.RequestException, RuntimeError) as exc:
            if isinstance(exc, AuthenticationError) and not isinstance(
                exc, TwoFactorRequired
            ):
                self.clients.pop(chat, None)
            self._alert(
                chat,
                "Reservation check paused after an error: "
                f"{type(exc).__name__}. "
                "I will read the ledger before the next attempt.",
            )

    def _alert(self, chat: int, message: str) -> None:
        key = (chat, message)
        if (
            self.store.user(chat)["last_error"] == message
            or key in self._pending_alerts
        ):
            return
        self._pending_alerts.add(key)

        def mark_delivered() -> None:
            try:
                exists = self.store.db.execute(
                    "SELECT 1 FROM users WHERE chat_id=?", (chat,)
                ).fetchone()
                if exists:
                    self.store.setting(chat, last_error=message)
            finally:
                self._pending_alerts.discard(key)

        send_after = getattr(self.telegram, "send_after", None)
        if send_after is None:
            self.telegram.send(chat, message)
            self.store.setting(chat, last_error=message)
            self._pending_alerts.discard(key)
        else:
            send_after(chat, message, mark_delivered)

    async def _reservation_loop(self, bot: Bot) -> None:
        while True:
            try:
                active_chats = self.store.active_users()
            except Exception as exc:
                LOG.error(
                    "Could not list active users (%s); retrying next cycle",
                    type(exc).__name__,
                )
                active_chats = []
            for chat in active_chats:
                async with self._action_lock:
                    try:
                        user = self.store.user(chat)
                        eligible = (
                            not user["paused"]
                            and user["username"] is not None
                            and user["password"] is not None
                            and chat not in self.pending
                        )
                        if eligible:
                            self.check_user(chat)
                    except Exception as exc:
                        LOG.error(
                            "Unexpected check failure for chat %s: %s",
                            chat,
                            type(exc).__name__,
                        )
                    await self.telegram.flush(bot)
            async with self._action_lock:
                await self.telegram.flush(bot)
            await asyncio.sleep(self.retry_seconds)

    async def run(self) -> None:
        bot = Bot(self.telegram.token)
        dispatcher = Dispatcher()

        @dispatcher.message()
        async def on_message(message: Message, bot: Bot) -> None:
            if message.chat.type != "private":
                return
            async with self._action_lock:
                text = message.text.strip() if message.text else ""
                if self.stage.get(message.chat.id) in (
                    "username",
                    "password",
                    "otp",
                ) and not text.startswith("/cancel"):
                    await self.telegram.delete_before_handling(
                        bot, message.chat.id, message.message_id
                    )
                try:
                    self.handle_message(message)
                except Exception as exc:
                    LOG.error(
                        "Failed to process message %s: %s",
                        message.message_id,
                        type(exc).__name__,
                    )
                    self.telegram.send(
                        message.chat.id,
                        "Command failed. Please try again later.",
                    )
                await self.telegram.flush(bot)

        @dispatcher.callback_query()
        async def on_callback(query: CallbackQuery, bot: Bot) -> None:
            if query.message is None or query.message.chat.type != "private":
                return
            async with self._action_lock:
                try:
                    await self.telegram.answer_before_handling(bot, query.id)
                    self.handle_callback(query)
                except Exception as exc:
                    LOG.error(
                        "Failed to process callback %s: %s",
                        query.id,
                        type(exc).__name__,
                    )
                await self.telegram.flush(bot)

        reservation_task = asyncio.create_task(self._reservation_loop(bot))
        try:
            await dispatcher.start_polling(
                bot,
                allowed_updates=dispatcher.resolve_used_update_types(),
                handle_as_tasks=False,
                close_bot_session=False,
            )
        finally:
            reservation_task.cancel()
            try:
                await reservation_task
            except asyncio.CancelledError:
                pass
            finally:
                await bot.session.close()


def main() -> None:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s"
    )
    token = os.environ["FOOD_BOT_TOKEN"]
    key = os.environ["FOOD_BOT_ENCRYPTION_KEY"]
    interval = int(os.getenv("FOOD_BOT_RETRY_SECONDS", "600"))
    if interval < 60:
        raise ValueError("retry interval must be at least 60 seconds")
    store = BotStore(os.getenv("FOOD_BOT_DB", "food-bot.sqlite3"), key)
    asyncio.run(ReservationBot(store, AiogramTelegram(token), interval).run())


if __name__ == "__main__":
    main()
