import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import requests
from cryptography.fernet import Fernet

from food_reserver import (
    AuthenticationError,
    PGUClient,
    PGUError,
    ReservationUncertain,
)
from food_reserver.bot import BotStore, ReservationBot


def calendar():
    return [
        {
            "DayDate": "1405/09/14",
            "DayTitle": "شنبه",
            "Meals": [
                {
                    "Id": 23,
                    "Date": "1405/09/14",
                    "MealId": 2,
                    "MealName": "ناهار",
                    "MealState": 0,
                    "LastReserved": [],
                    "FoodCountLimit": [
                        {"FoodType": 1, "PriceType": 2, "MaxCount": 1}
                    ],
                    "FoodMenu": [
                        {
                            "FoodId": fid,
                            "FoodName": name,
                            "FoodType": 1,
                            "SelfMenu": [
                                {
                                    "SelfId": 16,
                                    "SelfName": "سلف",
                                    "Price": 1850000,
                                    "Yarane": 1800000,
                                    "ShowPrice": 1850000,
                                }
                            ],
                        }
                        for fid, name in [
                            (10, "first"),
                            (20, "second"),
                            (30, "unwanted"),
                        ]
                    ],
                }
            ],
        }
    ]


def multi_meal_calendar(dinner_price=1850000):
    def meal(meal_id, name, food_ids, price=1850000):
        return {
            "Id": 20 + meal_id,
            "Date": "1405/09/14",
            "MealId": meal_id,
            "MealName": name,
            "MealState": 0,
            "LastReserved": [],
            "FoodCountLimit": [{"FoodType": 1, "PriceType": 2, "MaxCount": 1}],
            "FoodMenu": [
                {
                    "FoodId": food_id,
                    "FoodName": f"{name}-{food_id}",
                    "FoodType": 1,
                    "SelfMenu": [
                        {
                            "SelfId": 16,
                            "SelfName": "hall",
                            "Price": price,
                            "Yarane": 1800000,
                            "ShowPrice": price,
                        }
                    ],
                }
                for food_id in food_ids
            ],
        }

    return [
        {
            "DayDate": "1405/09/14",
            "DayTitle": "Saturday",
            "Meals": [
                meal(1, "breakfast", [101, 102]),
                meal(2, "lunch", [101, 102]),
                meal(3, "dinner", [101, 102], dinner_price),
            ],
        }
    ]


class Session(requests.Session):
    def __init__(self):
        super().__init__()
        self.payload = None
        self.ledger = []

    def get(self, url, *, params=None, timeout=None):
        if url.endswith("/Credit"):
            data = 400000
        elif params.get("lastdate") is not None:
            data = calendar()
        else:
            data = self.ledger
        response = requests.Response()
        response.url = url
        response.status_code = 200
        response.headers["Content-Type"] = "application/json"
        response._content = json.dumps(data).encode()
        return response

    def post(self, url, *, json=None, timeout=None):
        self.payload = json
        item = json[0]
        self.ledger = [
            {
                "Date": item["Date"],
                "MealID": item["MealId"],
                "FoodID": item["FoodId"],
                "SelfID": item["SelfId"],
                "Count": 1,
                "State": 2,
                "IsDeleted": False,
            }
        ]
        response = requests.Response()
        response.url = url
        response.status_code = 200
        response.headers["Content-Type"] = "application/json"
        response._content = b'[{"StateCode":0,"ReserveNumber":"test"}]'
        return response


class ReservationTests(unittest.TestCase):
    def test_subsidized_payload_and_ledger_verification(self):
        session = Session()
        client = PGUClient(session=session)
        result = client.reserve_food(
            "1405/09/14", 2, 20, 16, max_price_riyal=50000
        )
        self.assertEqual(result["StateCode"], 0)
        self.assertEqual(session.payload[0]["Price"], 50000)
        self.assertEqual(session.payload[0]["PriceType"], 2)
        self.assertEqual(session.payload[0]["Counts"], 1)

    def test_existing_meal_never_posts(self):
        session = Session()
        session.ledger = [
            {
                "Date": "1405/09/14",
                "MealID": 2,
                "State": 2,
                "Count": 1,
                "IsDeleted": False,
            }
        ]
        with self.assertRaises(PGUError):
            PGUClient(session=session).reserve_food(
                "1405/09/14", 2, 20, 16, max_price_riyal=50000
            )
        self.assertIsNone(session.payload)

    def test_price_cap_never_posts(self):
        session = Session()
        with self.assertRaises(PGUError):
            PGUClient(session=session).reserve_food(
                "1405/09/14", 2, 20, 16, max_price_riyal=49999
            )
        self.assertIsNone(session.payload)


class TelegramStub:
    def __init__(self):
        self.messages = []
        self.keyboards = []

    def call(self, method, **params):
        return True

    def send(self, chat, text, keyboard=None):
        self.messages.append(text)
        self.keyboards.append(keyboard)


class ClientStub:
    def __init__(self, week=None):
        self.calls = []
        self.meal_calls = []
        self.ledger = []
        self.week = week or calendar()

    def get_week(self, offset):
        return self.week

    def get_reserved_food(self, start, end):
        return self.ledger

    def reserve_food(self, date, meal, food, hall, **kwargs):
        self.calls.append(food)
        self.meal_calls.append((date, meal, food, hall))
        if food == 10:
            return {"StateCode": 7, "StateMessage": "capacity ended"}
        self.ledger = [
            {
                "Date": date,
                "MealID": meal,
                "State": 2,
                "FoodID": food,
                "SelfID": hall,
                "Count": 1,
            }
        ]
        return {"StateCode": 0}


class BotTests(unittest.TestCase):
    def test_interrupted_legacy_migration_rolls_back_for_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bot.db"
            db = sqlite3.connect(path)
            db.executescript("""
                CREATE TABLE users (
                    chat_id INTEGER PRIMARY KEY, username BLOB, password BLOB,
                    paused INTEGER NOT NULL DEFAULT 1,
                    max_price INTEGER NOT NULL DEFAULT 0,
                    week_offset INTEGER NOT NULL DEFAULT 1,
                    meal_id INTEGER NOT NULL DEFAULT 2,
                    last_error TEXT NOT NULL DEFAULT ''
                );
                CREATE TABLE foods (
                    food_id INTEGER PRIMARY KEY, name TEXT NOT NULL
                );
                CREATE TABLE preferences (
                    chat_id INTEGER NOT NULL, food_id INTEGER NOT NULL,
                    priority INTEGER NOT NULL,
                    PRIMARY KEY (chat_id, food_id)
                );
                INSERT INTO users(chat_id, meal_id) VALUES (123, 3);
                INSERT INTO foods VALUES (10, 'first'), (20, 'second');
                INSERT INTO preferences VALUES (123, 10, 1), (123, 20, 2);
            """)
            db.close()

            class InterruptedConnection(sqlite3.Connection):
                def execute(self, sql, parameters=(), /):
                    if sql.lstrip().startswith(
                        "INSERT INTO preferences(chat_id, meal_id"
                    ):
                        raise RuntimeError("simulated migration interruption")
                    return super().execute(sql, parameters)

            interrupted = sqlite3.connect(path, factory=InterruptedConnection)
            with patch(
                "food_reserver.bot.sqlite3.connect", return_value=interrupted
            ):
                with self.assertRaisesRegex(
                    RuntimeError, "simulated migration interruption"
                ):
                    BotStore(str(path), Fernet.generate_key().decode())
            interrupted.close()

            restarted = BotStore(str(path), Fernet.generate_key().decode())
            self.assertEqual(
                [r["food_id"] for r in restarted.preferences(123, 3)], [10, 20]
            )

    def test_legacy_inline_buttons_cannot_change_a_different_meals_list(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = BotStore(
                str(Path(tmp) / "bot.db"), Fernet.generate_key().decode()
            )
            store.catalog(calendar())
            store.toggle(123, 1, 10)
            store.toggle(123, 3, 20)
            store.setting(123, meal_id=1)
            before_breakfast = [
                r["food_id"] for r in store.preferences(123, 1)
            ]
            before_dinner = [r["food_id"] for r in store.preferences(123, 3)]
            tg = TelegramStub()
            bot = ReservationBot(store, tg)

            bot.handle(
                {
                    "callback_query": {
                        "id": "old-toggle",
                        "data": "t:20:0",
                        "message": {"chat": {"type": "private", "id": 123}},
                    }
                }
            )
            bot.handle(
                {
                    "callback_query": {
                        "id": "old-priority",
                        "data": "d:10",
                        "message": {"chat": {"type": "private", "id": 123}},
                    }
                }
            )

            self.assertEqual(
                [r["food_id"] for r in store.preferences(123, 1)],
                before_breakfast,
            )
            self.assertEqual(
                [r["food_id"] for r in store.preferences(123, 3)],
                before_dinner,
            )
            self.assertTrue(
                all("reopen" in message.lower() for message in tg.messages)
            )

    def test_all_meal_check_uses_each_meals_own_priority(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = BotStore(
                str(Path(tmp) / "bot.db"), Fernet.generate_key().decode()
            )
            chat = 123
            week = multi_meal_calendar()
            store.catalog(week)
            for food_id in (101, 102):
                store.toggle(chat, 1, food_id)
            store.move(chat, 1, 102, -1)
            store.toggle(chat, 2, 101)
            store.toggle(chat, 2, 102)
            store.toggle(chat, 3, 102)
            store.setting(chat, meal_id=0, max_price=50000, paused=0)

            bot = ReservationBot(store, TelegramStub())
            client = ClientStub(week)
            bot.clients[chat] = client
            bot.check_user(chat)

            self.assertEqual(
                client.meal_calls,
                [
                    ("1405/09/14", 1, 102, 16),
                    ("1405/09/14", 2, 101, 16),
                    ("1405/09/14", 3, 102, 16),
                ],
            )

    def test_single_meal_check_uses_selected_meal_with_shared_menu(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = BotStore(
                str(Path(tmp) / "bot.db"), Fernet.generate_key().decode()
            )
            chat = 123
            week = multi_meal_calendar()
            store.catalog(week)
            store.toggle(chat, 1, 102)
            store.toggle(chat, 2, 101)
            store.toggle(chat, 3, 102)
            store.setting(chat, meal_id=2, max_price=50000, paused=0)

            bot = ReservationBot(store, TelegramStub())
            client = ClientStub(week)
            bot.clients[chat] = client
            bot.check_user(chat)

            self.assertEqual(client.meal_calls, [("1405/09/14", 2, 101, 16)])

    def test_all_meal_check_respects_ledger_and_price_cap(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = BotStore(
                str(Path(tmp) / "bot.db"), Fernet.generate_key().decode()
            )
            chat = 123
            week = multi_meal_calendar(dinner_price=1900000)
            store.catalog(week)
            for meal_id, food_id in ((1, 101), (2, 101), (3, 101)):
                store.toggle(chat, meal_id, food_id)
            store.setting(chat, meal_id=0, max_price=50000, paused=0)

            bot = ReservationBot(store, TelegramStub())
            client = ClientStub(week)
            client.ledger = [
                {
                    "Date": "1405/09/14",
                    "MealID": 2,
                    "State": 2,
                    "Count": 1,
                    "IsDeleted": False,
                }
            ]
            bot.clients[chat] = client
            bot.check_user(chat)

            self.assertEqual(client.meal_calls, [("1405/09/14", 1, 101, 16)])

    def test_resume_requires_preferences_for_selected_meal_but_any_in_all_mode(
        self,
    ):
        with tempfile.TemporaryDirectory() as tmp:
            store = BotStore(
                str(Path(tmp) / "bot.db"), Fernet.generate_key().decode()
            )
            chat = 123
            store.save_account(chat, "test-user", "test-password")
            store.catalog(calendar())
            store.toggle(chat, 1, 10)
            store.setting(chat, max_price=50000, meal_id=2)
            tg = TelegramStub()
            bot = ReservationBot(store, tg)

            bot.handle(
                {
                    "message": {
                        "chat": {"id": chat, "type": "private"},
                        "message_id": 1,
                        "text": "/resume",
                    }
                }
            )
            self.assertEqual(store.user(chat)["paused"], 1)
            self.assertIn("/foods <meal>", tg.messages[-1])

            store.setting(chat, meal_id=0)
            bot.handle(
                {
                    "message": {
                        "chat": {"id": chat, "type": "private"},
                        "message_id": 2,
                        "text": "/resume",
                    }
                }
            )
            self.assertEqual(store.user(chat)["paused"], 0)

    def test_all_meal_mode_and_food_priorities_are_scoped_by_meal(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = BotStore(
                str(Path(tmp) / "bot.db"), Fernet.generate_key().decode()
            )
            store.catalog(calendar())
            tg = TelegramStub()
            bot = ReservationBot(store, tg)

            def send(text, message_id):
                bot.handle(
                    {
                        "message": {
                            "chat": {"type": "private", "id": 123},
                            "message_id": message_id,
                            "text": text,
                        }
                    }
                )

            def click(data):
                bot.handle(
                    {
                        "callback_query": {
                            "id": "cb",
                            "data": data,
                            "message": {
                                "chat": {"type": "private", "id": 123}
                            },
                        }
                    }
                )

            send("/meal all", 1)
            self.assertEqual(store.user(123)["meal_id"], 0)
            self.assertIn("all", tg.messages[-1].lower())

            send("/foods", 2)
            self.assertIn("meal", tg.messages[-1].lower())
            send("/priority", 3)
            self.assertIn("meal", tg.messages[-1].lower())

            send("/foods lunch", 4)
            self.assertIn(
                "t:2:10:0",
                [row[0]["callback_data"] for row in tg.keyboards[-1]],
            )
            click("t:2:10:0")
            click("t:2:20:0")
            send("/priority lunch", 5)
            callbacks = [
                button["callback_data"]
                for row in tg.keyboards[-1]
                for button in row
            ]
            self.assertIn("d:2:10", callbacks)
            click("d:2:10")
            self.assertEqual(
                [r["food_id"] for r in store.preferences(123, 2)], [20, 10]
            )

            send("/foods breakfast", 6)
            self.assertIn(
                "t:1:10:0",
                [row[0]["callback_data"] for row in tg.keyboards[-1]],
            )
            click("t:1:10:0")
            self.assertEqual(
                [r["food_id"] for r in store.preferences(123, 1)], [10]
            )
            self.assertEqual(
                [r["food_id"] for r in store.preferences(123, 2)], [20, 10]
            )

            before = [r["food_id"] for r in store.preferences(123, 2)]
            store.save_account(123, "test-user", "test-password")
            with patch.object(bot, "refresh_catalog") as refresh:
                send("/foods brunch", 7)
                refresh.assert_not_called()
                send("/foods", 8)
                refresh.assert_not_called()
            self.assertIn("breakfast", tg.messages[-1].lower())
            self.assertEqual(store.user(123)["meal_id"], 0)
            self.assertEqual(
                [r["food_id"] for r in store.preferences(123, 2)], before
            )

            send("/status", 9)
            self.assertIn("Wanted foods: 3", tg.messages[-1])
            send("/meal dinner", 10)
            self.assertEqual(store.user(123)["meal_id"], 3)
            send("/status", 11)
            self.assertIn("dinner", tg.messages[-1].lower())
            send("/help", 12)
            self.assertIn("/meal breakfast|lunch|dinner|all", tg.messages[-1])
            self.assertIn("/foods breakfast|lunch|dinner", tg.messages[-1])

    def test_legacy_preferences_migrate_to_selected_meal_and_isolate_lists(
        self,
    ):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bot.db"
            db = sqlite3.connect(path)
            db.executescript("""
                CREATE TABLE users (
                    chat_id INTEGER PRIMARY KEY, username BLOB, password BLOB,
                    paused INTEGER NOT NULL DEFAULT 1,
                    max_price INTEGER NOT NULL DEFAULT 0,
                    week_offset INTEGER NOT NULL DEFAULT 1,
                    meal_id INTEGER NOT NULL DEFAULT 2,
                    last_error TEXT NOT NULL DEFAULT ''
                );
                CREATE TABLE foods (
                    food_id INTEGER PRIMARY KEY, name TEXT NOT NULL
                );
                CREATE TABLE preferences (
                    chat_id INTEGER NOT NULL, food_id INTEGER NOT NULL,
                    priority INTEGER NOT NULL,
                    PRIMARY KEY (chat_id, food_id)
                );
                INSERT INTO users(chat_id, meal_id) VALUES (123, 3);
                INSERT INTO foods VALUES (10, 'first'), (20, 'second'),
                                       (30, 'third');
                INSERT INTO preferences VALUES (123, 10, 1), (123, 20, 2);
            """)
            db.commit()
            db.close()

            store = BotStore(str(path), Fernet.generate_key().decode())
            self.assertEqual(
                [r["food_id"] for r in store.preferences(123, 3)], [10, 20]
            )
            self.assertEqual(store.preferences(123, 1), [])
            self.assertEqual(store.preferences(123, 2), [])

            store.toggle(123, 1, 30)
            store.move(123, 3, 20, -1)
            self.assertEqual(
                [r["food_id"] for r in store.preferences(123, 3)], [20, 10]
            )
            self.assertEqual(
                [r["food_id"] for r in store.preferences(123, 1)], [30]
            )
            store.toggle(123, 1, 30)
            self.assertEqual(store.preferences(123, 1), [])
            self.assertEqual(
                [r["food_id"] for r in store.preferences(123, 3)], [20, 10]
            )
            self.assertTrue(store.has_preferences(123))
            self.assertFalse(store.has_preferences(999))

            store.setting(123, meal_id=0)
            with self.assertRaises(ValueError):
                store.toggle(123, 10)
            with self.assertRaises(ValueError):
                store.move(123, 20, -1)
            self.assertEqual(
                store.db.execute(
                    "SELECT COUNT(*) FROM preferences "
                    "WHERE chat_id=123 AND meal_id=0"
                ).fetchone()[0],
                0,
            )

    def test_account_login_preflight_failure_explains_pgu_connection_issue(
        self,
    ):
        class UnreachablePGUClient:
            def login(self, username, password):
                raise AuthenticationError(
                    "identity GET failed"
                ) from requests.ReadTimeout("timed out")

        with tempfile.TemporaryDirectory() as tmp:
            store = BotStore(
                str(Path(tmp) / "bot.db"), Fernet.generate_key().decode()
            )
            tg = TelegramStub()
            bot = ReservationBot(store, tg)
            updates = [
                {
                    "message": {
                        "chat": {"type": "private", "id": 123},
                        "message_id": 1,
                        "text": "/account",
                    }
                },
                {
                    "message": {
                        "chat": {"type": "private", "id": 123},
                        "message_id": 2,
                        "text": "test-user",
                    }
                },
                {
                    "message": {
                        "chat": {"type": "private", "id": 123},
                        "message_id": 3,
                        "text": "test-password",
                    }
                },
            ]
            with patch("food_reserver.bot.PGUClient", UnreachablePGUClient):
                for update in updates:
                    bot.handle(update)

            self.assertIn("password was not sent", tg.messages[-1].lower())
            self.assertIn("try /account again", tg.messages[-1].lower())
            self.assertIsNone(store.account(123))

    def test_falls_back_to_second_wanted_food_and_never_uses_unwanted(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = BotStore(
                str(Path(tmp) / "bot.db"), Fernet.generate_key().decode()
            )
            chat = 123
            store.catalog(calendar())
            store.toggle(chat, 10)
            store.toggle(chat, 20)
            store.setting(chat, max_price=50000, paused=0)
            tg = TelegramStub()
            bot = ReservationBot(store, tg)
            client = ClientStub()
            bot.clients[chat] = client
            bot.check_user(chat)
            self.assertEqual(client.calls, [10, 20])
            self.assertEqual(
                len([m for m in tg.messages if m.startswith("Confirmed:")]), 1
            )
            bot.check_user(chat)
            self.assertEqual(client.calls, [10, 20])

    def test_uncertain_submission_does_not_try_second_food(self):
        class UncertainClient(ClientStub):
            def reserve_food(self, date, meal, food, hall, **kwargs):
                self.calls.append(food)
                raise ReservationUncertain("timeout")

        with tempfile.TemporaryDirectory() as tmp:
            store = BotStore(
                str(Path(tmp) / "bot.db"), Fernet.generate_key().decode()
            )
            store.catalog(calendar())
            store.toggle(123, 10)
            store.toggle(123, 20)
            store.setting(123, max_price=50000, paused=0)
            bot = ReservationBot(store, TelegramStub())
            client = UncertainClient()
            bot.clients[123] = client
            bot.check_user(123)
            self.assertEqual(client.calls, [10])

    def test_password_is_encrypted_and_paused_check_does_not_book(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bot.db"
            store = BotStore(str(path), Fernet.generate_key().decode())
            store.save_account(123, "test-user", "test-password")
            self.assertEqual(
                store.account(123), ("test-user", "test-password")
            )
            self.assertNotIn(b"test-password", path.read_bytes())
            store.catalog(calendar())
            store.toggle(123, 10)
            store.setting(123, max_price=50000, meal_id=0)
            tg = TelegramStub()
            bot = ReservationBot(store, tg)
            client = ClientStub()
            bot.clients[123] = client
            bot.handle(
                {
                    "message": {
                        "chat": {"id": 123, "type": "private"},
                        "message_id": 1,
                        "text": "/check",
                    }
                }
            )
            self.assertEqual(client.calls, [])
            self.assertIn("paused", tg.messages[-1])


if __name__ == "__main__":
    unittest.main()
