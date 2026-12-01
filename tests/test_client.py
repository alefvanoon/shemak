import unittest

import requests

from food_reserver import AuthenticationError, PGUClient, ProtocolError, TwoFactorRequired


def day(date, food_id, reserved=False):
    return {
        "DayDate": date,
        "DayTitle": "شنبه",
        "Meals": [{
            "MealId": 2,
            "MealName": "ناهار",
            "MealState": 0,
            "FoodMenu": [{
                "FoodId": food_id,
                "FoodName": "غذا",
                "FoodType": 1,
                "SelfMenu": [{"SelfId": 23, "SelfName": "سلف", "Price": 1850000,
                              "Yarane": 1800000, "ShowPrice": 1850000,
                              "MaxReserveCount": 75}],
            }],
            "LastReserved": [{"ReserveId": 123}] if reserved else [],
        }],
    }


class FakeSession(requests.Session):
    def __init__(self, replies):
        super().__init__()
        self.replies = replies
        self.calls = []

    def get(self, url, *, params=None, timeout=None):
        self.calls.append((url, params, timeout))
        payload = self.replies.pop(0)
        response = requests.Response()
        response.status_code = 200
        response.url = url
        response.headers["Content-Type"] = "application/json"
        import json
        response._content = json.dumps(payload).encode()
        return response


def login_page(error=None):
    import html
    import json
    model = {"loginUrl": "/identity/login?signin=test-challenge",
             "antiForgery": {"name": "idsrv.xsrf", "value": "test-token"},
             "username": "example", "errorMessage": error}
    return '<script id="modelJson" type="application/json">' + html.escape(json.dumps(model)) + '</script>'


class LoginSession(FakeSession):
    def __init__(self, pages, replies):
        super().__init__(replies)
        self.pages = pages
        self.posts = []

    def request(self, method, url, *, timeout=None, **kwargs):
        self.posts.append((method, url, kwargs))
        response = requests.Response()
        response.status_code = 200
        response.url = url
        response._content = self.pages.pop(0).encode()
        response.headers["Content-Type"] = "text/html"
        return response


class ClientTests(unittest.TestCase):
    def test_next_week_menu_navigates_from_current_first_date(self):
        session = FakeSession([[day("1405/09/07", 10)], [day("1405/09/14", 166)]])
        client = PGUClient(session=session)
        offers = client.next_week_food_list()
        self.assertEqual(session.calls[0][1], {"lastdate": "", "navigation": 0})
        self.assertEqual(session.calls[1][1], {"lastdate": "1405/09/07", "navigation": 7})
        self.assertEqual(offers[0]["FoodId"], 166)
        self.assertEqual(offers[0]["SubsidizedPrice"], 50000)

    def test_reserved_next_week_uses_ledger_and_week_dates(self):
        session = FakeSession([
            [day("1405/09/07", 10)],
            [day("1405/09/14", 166, True), day("1405/09/20", 167)],
            [{"ReserveId": 17, "Date": "1405/09/14"}],
        ])
        result = PGUClient(session=session).reserved_food_next_week()
        self.assertEqual(result, [{"ReserveId": 17, "Date": "1405/09/14"}])
        self.assertEqual(session.calls[2][1], {"fromdate": "1405/09/14", "todate": "1405/09/20"})

    def test_cookie_login_validates_credit(self):
        session = FakeSession([400000])
        client = PGUClient(session=session)
        client.login_with_cookie_header("session=value; other=token")
        self.assertEqual(session.cookies.get("session", domain="self.pgu.ac.ir", path="/"), "value")
        self.assertEqual(session.calls[0][0], "https://self.pgu.ac.ir/api/v0/Credit")

    def test_html_login_response_is_rejected(self):
        session = FakeSession([400000])
        original_get = session.get

        def html_get(*args, **kwargs):
            response = original_get(*args, **kwargs)
            response.headers["Content-Type"] = "text/html"
            return response

        session.get = html_get
        with self.assertRaises(AuthenticationError):
            PGUClient(session=session).login_with_cookie_header("session=value")
        self.assertEqual(len(session.cookies), 0)

    def test_password_login_posts_challenge_token_and_verifies_credit(self):
        session = LoginSession([login_page(), "<main>signed in</main>"], [0, 400000])
        PGUClient(session=session).login("user", "secret")
        self.assertEqual(session.calls[0][1], {"isactive": "wehavecaptcha"})
        method, url, options = session.posts[1]
        self.assertEqual((method, url), ("POST", "https://self.pgu.ac.ir/identity/login?signin=test-challenge"))
        self.assertEqual(options["data"], {"idsrv.xsrf": "test-token", "username": "user", "password": "secret"})

    def test_two_factor_challenge_and_otp_submission(self):
        session = LoginSession([login_page(), login_page("2FA120 one-time code"), "<main>signed in</main>"], [0, 400000])
        client = PGUClient(session=session)
        with self.assertRaises(TwoFactorRequired):
            client.login("user", "secret")
        client.submit_otp("1234")
        self.assertEqual(session.posts[2][2]["data"]["password"], "OTP_1234")

    def test_unexpected_calendar_response_fails(self):
        with self.assertRaises(ProtocolError):
            PGUClient(session=FakeSession([{"error": "no calendar"}])).get_week()


if __name__ == "__main__":
    unittest.main()
