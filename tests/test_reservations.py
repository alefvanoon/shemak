import json
import tempfile
import unittest
from pathlib import Path

import requests
from cryptography.fernet import Fernet

from food_reserver import PGUClient, PGUError, ReservationUncertain
from food_reserver.bot import BotStore, ReservationBot


def calendar():
    return [{"DayDate": "1405/09/14", "DayTitle": "شنبه", "Meals": [{
        "Id": 23, "Date": "1405/09/14", "MealId": 2, "MealName": "ناهار",
        "MealState": 0, "LastReserved": [],
        "FoodCountLimit": [{"FoodType": 1, "PriceType": 2, "MaxCount": 1}],
        "FoodMenu": [{
            "FoodId": fid, "FoodName": name, "FoodType": 1,
            "SelfMenu": [{"SelfId": 16, "SelfName": "سلف", "Price": 1850000,
                          "Yarane": 1800000, "ShowPrice": 1850000}],
        } for fid, name in [(10, "first"), (20, "second"), (30, "unwanted")]],
    }]}]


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
        self.ledger = [{"Date": item["Date"], "MealID": item["MealId"],
                        "FoodID": item["FoodId"], "SelfID": item["SelfId"],
                        "Count": 1, "State": 2, "IsDeleted": False}]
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
        result = client.reserve_food("1405/09/14", 2, 20, 16, max_price_riyal=50000)
        self.assertEqual(result["StateCode"], 0)
        self.assertEqual(session.payload[0]["Price"], 50000)
        self.assertEqual(session.payload[0]["PriceType"], 2)
        self.assertEqual(session.payload[0]["Counts"], 1)

    def test_existing_meal_never_posts(self):
        session = Session()
        session.ledger = [{"Date": "1405/09/14", "MealID": 2, "State": 2,
                           "Count": 1, "IsDeleted": False}]
        with self.assertRaises(PGUError):
            PGUClient(session=session).reserve_food("1405/09/14", 2, 20, 16, max_price_riyal=50000)
        self.assertIsNone(session.payload)

    def test_price_cap_never_posts(self):
        session = Session()
        with self.assertRaises(PGUError):
            PGUClient(session=session).reserve_food("1405/09/14", 2, 20, 16, max_price_riyal=49999)
        self.assertIsNone(session.payload)


class TelegramStub:
    def __init__(self):
        self.messages = []

    def send(self, chat, text, keyboard=None):
        self.messages.append(text)


class ClientStub:
    def __init__(self):
        self.calls = []
        self.ledger = []

    def get_week(self, offset):
        return calendar()

    def get_reserved_food(self, start, end):
        return self.ledger

    def reserve_food(self, date, meal, food, hall, **kwargs):
        self.calls.append(food)
        if food == 10:
            return {"StateCode": 7, "StateMessage": "capacity ended"}
        self.ledger = [{"Date": date, "MealID": meal, "State": 2,
                        "FoodID": food, "SelfID": hall, "Count": 1}]
        return {"StateCode": 0}


class BotTests(unittest.TestCase):
    def test_falls_back_to_second_wanted_food_and_never_uses_unwanted(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = BotStore(str(Path(tmp)/"bot.db"), Fernet.generate_key().decode())
            chat = 123
            store.catalog(calendar())
            store.toggle(chat, 10)
            store.toggle(chat, 20)
            store.setting(chat, max_price=50000)
            tg = TelegramStub()
            bot = ReservationBot(store, tg)
            client = ClientStub()
            bot.clients[chat] = client
            bot.check_user(chat)
            self.assertEqual(client.calls, [10, 20])
            self.assertEqual(len([m for m in tg.messages if m.startswith("Confirmed:")]), 1)
            bot.check_user(chat)
            self.assertEqual(client.calls, [10, 20])

    def test_uncertain_submission_does_not_try_second_food(self):
        class UncertainClient(ClientStub):
            def reserve_food(self, date, meal, food, hall, **kwargs):
                self.calls.append(food)
                raise ReservationUncertain("timeout")

        with tempfile.TemporaryDirectory() as tmp:
            store = BotStore(str(Path(tmp)/"bot.db"), Fernet.generate_key().decode())
            store.catalog(calendar())
            store.toggle(123, 10)
            store.toggle(123, 20)
            store.setting(123, max_price=50000)
            bot = ReservationBot(store, TelegramStub())
            client = UncertainClient()
            bot.clients[123] = client
            bot.check_user(123)
            self.assertEqual(client.calls, [10])

    def test_password_is_encrypted_and_paused_check_does_not_book(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"bot.db"
            store = BotStore(str(path), Fernet.generate_key().decode())
            store.save_account(123, "test-user", "test-password")
            self.assertEqual(store.account(123), ("test-user", "test-password"))
            self.assertNotIn(b"test-password", path.read_bytes())
            store.catalog(calendar())
            store.toggle(123, 10)
            store.setting(123, max_price=50000)
            tg = TelegramStub()
            bot = ReservationBot(store, tg)
            client = ClientStub()
            bot.clients[123] = client
            bot.handle({"message": {"chat": {"id": 123, "type": "private"},
                                    "message_id": 1, "text": "/check"}})
            self.assertEqual(client.calls, [])
            self.assertIn("paused", tg.messages[-1])


if __name__ == "__main__":
    unittest.main()
