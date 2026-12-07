"""PGU food API client.

The food endpoints and their query parameters were checked against the
portal's JavaScript and a signed-in browser session on 2026-12-01. The
credential form is separate from the food API.
"""

from __future__ import annotations

import re
import html
import json
from collections.abc import Mapping
from http.cookies import SimpleCookie
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urljoin, urlsplit

import requests


class PGUError(RuntimeError):
    """The portal request failed."""


class AuthenticationError(PGUError):
    """The supplied session is absent or expired."""


class TwoFactorRequired(AuthenticationError):
    """Password accepted; call submit_otp with the user's one-time code."""


class ProtocolError(PGUError):
    """The portal returned a response with an unexpected shape."""


class ReservationUncertain(PGUError):
    """A submission may have reached the server; read the ledger before
    retrying.
    """


_JALALI_DATE = re.compile(r"^[0-9]{4}/[0-9]{2}/[0-9]{2}$")


class _ModelParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.in_model = False
        self.parts: list[str] = []

    def handle_starttag(
        self, tag: str, attrs: list[tuple[str, str | None]]
    ) -> None:
        if tag == "script" and dict(attrs).get("id") == "modelJson":
            self.in_model = True

    def handle_endtag(self, tag: str) -> None:
        if tag == "script":
            self.in_model = False

    def handle_data(self, data: str) -> None:
        if self.in_model:
            self.parts.append(data)


class _FormPostParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.in_title = False
        self.title_parts: list[str] = []
        self.script_sources: list[str] = []
        self.forms: list[dict[str, Any]] = []
        self.current_form: dict[str, Any] | None = None

    def handle_starttag(
        self, tag: str, attrs: list[tuple[str, str | None]]
    ) -> None:
        values = dict(attrs)
        if tag == "title":
            self.in_title = True
        elif tag == "script" and values.get("src"):
            self.script_sources.append(values["src"] or "")
        elif tag == "form":
            form = {
                "method": (values.get("method") or "get").lower(),
                "action": values.get("action") or "",
                "fields": {},
            }
            self.forms.append(form)
            self.current_form = form
        elif tag == "input" and self.current_form is not None:
            name = values.get("name")
            if name and (values.get("type") or "").lower() == "hidden":
                self.current_form["fields"][name] = values.get("value") or ""

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self.in_title = False
        elif tag == "form":
            self.current_form = None

    def handle_data(self, data: str) -> None:
        if self.in_title:
            self.title_parts.append(data)

    @property
    def is_oidc_form_post(self) -> bool:
        title = "".join(self.title_parts).strip()
        has_autosubmit_script = any(
            urlsplit(source).path.endswith("/app.FormPostResponse.js")
            for source in self.script_sources
        )
        return title == "Submit this form" and has_autosubmit_script


class PGUClient:
    """Client for the portal's existing authenticated HTTP session.

    No credentials or cookies are written to disk. Use ``login`` with the
    identity form or import a signed-in browser session. The caller owns the
    underlying requests session and should close it when finished.
    """

    def __init__(
        self,
        base_url: str = "https://self.pgu.ac.ir/",
        *,
        session: requests.Session | None = None,
        timeout: float = 20.0,
    ) -> None:
        parts = urlsplit(base_url)
        if (
            parts.scheme != "https"
            or not parts.netloc
            or parts.username
            or parts.password
        ):
            raise ValueError(
                "base_url must be an HTTPS origin without credentials"
            )
        if parts.path not in ("", "/") or parts.query or parts.fragment:
            raise ValueError(
                "base_url must be an HTTPS origin, "
                "e.g. https://self.pgu.ac.ir/"
            )
        if timeout <= 0:
            raise ValueError("timeout must be positive")
        self.base_url = base_url.rstrip("/") + "/"
        self.session = session if session is not None else requests.Session()
        self.timeout = timeout
        self._pending_otp: dict[str, Any] | None = None

    def login(self, username: str, password: str) -> None:
        """Sign in through the identity challenge's normal HTML form.

        The client follows the portal's same-origin OIDC form-post response
        before verifying the authenticated session. CAPTCHA is unsupported;
        use a browser session if the portal enables it. A caller can complete
        a requested two-factor challenge with ``submit_otp``.
        """
        if not username or not password:
            raise ValueError("username and password must be nonempty")
        self._pending_otp = None
        page = self._auth_request("GET", self.base_url)
        model = self._login_model(page.text)
        if model is None:
            # A caller may have supplied an already authenticated session.
            self.wallet_balance()
            return
        # The login page checks whether a CAPTCHA is enabled. Never submit
        # credentials if a human challenge is required.
        captcha = self._get(
            "api/v0/Captcha", params={"isactive": "wehavecaptcha"}
        )
        if captcha != 0:
            raise AuthenticationError(
                "CAPTCHA is enabled; sign in in your browser and import "
                "the session cookie"
            )
        self._submit_login(model, username, password)

    def submit_otp(self, code: str) -> None:
        """Complete an identity challenge that requested a four-digit OTP."""
        if not re.fullmatch(r"[0-9]{4}", code):
            raise ValueError("OTP must be four digits")
        if self._pending_otp is None:
            raise AuthenticationError("no pending two-factor login")
        model = self._pending_otp
        username = model.get("username")
        if not isinstance(username, str) or not username:
            raise ProtocolError(
                "two-factor challenge did not retain the username"
            )
        self._submit_login(model, username, "OTP_" + code)

    def _submit_login(
        self, model: dict[str, Any], username: str, password: str
    ) -> None:
        action = model.get("loginUrl")
        token = model.get("antiForgery")
        if not isinstance(action, str) or not isinstance(token, dict):
            raise ProtocolError(
                "identity challenge is missing its form action or "
                "anti-forgery token"
            )
        name, value = token.get("name"), token.get("value")
        if not isinstance(name, str) or not isinstance(value, str):
            raise ProtocolError(
                "identity challenge has an invalid anti-forgery token"
            )
        target = urljoin(self.base_url, action)
        if urlsplit(target).netloc != urlsplit(
            self.base_url
        ).netloc or not urlsplit(target).path.startswith("/identity/login"):
            raise ProtocolError(
                "identity challenge has an unexpected form destination"
            )
        page = self._auth_request(
            "POST",
            target,
            data={name: value, "username": username, "password": password},
            headers={"Referer": urljoin(self.base_url, action)},
        )
        page = self._complete_oidc_form_post(page)
        next_model = self._login_model(page.text)
        if next_model is not None:
            message = (
                next_model.get("errorMessage") or "login was not accepted"
            )
            if isinstance(message, str) and (
                message.startswith("2FA") or message.startswith("W2FA")
            ):
                self._pending_otp = next_model
                raise TwoFactorRequired(
                    "a four-digit one-time code is required"
                )
            self._pending_otp = None
            raise AuthenticationError(f"portal login was rejected: {message}")
        self._pending_otp = None
        # A redirect alone does not establish authentication.
        self.wallet_balance()

    def _complete_oidc_form_post(
        self, response: requests.Response
    ) -> requests.Response:
        for _ in range(3):
            parser = _FormPostParser()
            parser.feed(response.text)
            if not parser.is_oidc_form_post:
                return response
            if len(parser.forms) != 1:
                raise ProtocolError(
                    "identity form-post response has an unexpected form"
                )
            form = parser.forms[0]
            fields = form["fields"]
            if (
                form["method"] != "post"
                or not {"id_token", "state"} <= fields.keys()
            ):
                raise ProtocolError(
                    "identity form-post response is incomplete"
                )
            target = urljoin(response.url, form["action"] or response.url)
            target_parts = urlsplit(target)
            base_parts = urlsplit(self.base_url)
            if (
                target_parts.scheme != "https"
                or target_parts.netloc != base_parts.netloc
            ):
                raise ProtocolError(
                    "identity form-post destination is outside the "
                    "portal origin"
                )
            origin = f"{base_parts.scheme}://{base_parts.netloc}"
            response = self._auth_request(
                "POST",
                target,
                data=fields,
                headers={"Origin": origin, "Referer": response.url},
            )
        parser = _FormPostParser()
        parser.feed(response.text)
        if parser.is_oidc_form_post:
            raise ProtocolError("identity form-post response did not complete")
        return response

    def _auth_request(
        self, method: str, url: str, **kwargs: Any
    ) -> requests.Response:
        try:
            response = self.session.request(
                method, url, timeout=self.timeout, **kwargs
            )
            response.raise_for_status()
        except requests.RequestException as exc:
            raise AuthenticationError(f"identity {method} failed") from exc
        if urlsplit(response.url).netloc != urlsplit(self.base_url).netloc:
            raise AuthenticationError("identity flow left the portal origin")
        return response

    @staticmethod
    def _login_model(page_html: str) -> dict[str, Any] | None:
        parser = _ModelParser()
        parser.feed(page_html)
        if not parser.parts:
            return None
        try:
            result = json.loads(html.unescape("".join(parser.parts)))
        except ValueError as exc:
            raise ProtocolError(
                "identity challenge has an unreadable model"
            ) from exc
        if not isinstance(result, dict):
            raise ProtocolError("identity challenge has an unexpected model")
        return result

    def login_with_cookies(self, cookies: Mapping[str, str]) -> None:
        """Reuse a signed-in portal session, then verify it with the credit
        API.

        Obtain the cookies from your own signed-in browser; do not commit them
        to source control. The server may require multiple cookies.
        """
        if not cookies:
            raise ValueError("at least one session cookie is required")
        for name, value in cookies.items():
            if not name or not value:
                raise ValueError("cookie names and values must be nonempty")
        previous_cookies = self.session.cookies.copy()
        for name, value in cookies.items():
            self.session.cookies.set(
                name, value, domain=urlsplit(self.base_url).hostname, path="/"
            )
        try:
            self.wallet_balance()
        except Exception:
            self.session.cookies.clear()
            self.session.cookies.update(previous_cookies)
            raise

    def login_with_cookie_header(self, cookie_header: str) -> None:
        """Accept a browser's Cookie request header without storing it on
        disk.
        """
        parsed = SimpleCookie()
        try:
            parsed.load(cookie_header)
        except Exception as exc:
            raise ValueError("invalid Cookie header") from exc
        if not parsed:
            raise ValueError("Cookie header has no cookies")
        self.login_with_cookies(
            {name: morsel.value for name, morsel in parsed.items()}
        )

    def wallet_balance(self) -> int:
        """Return the main food-wallet balance in rial."""
        value = self._get("api/v0/Credit")
        if isinstance(value, bool) or not isinstance(value, int):
            raise ProtocolError("Credit API did not return an integer balance")
        return value

    def get_week(self, offset: int = 0) -> list[dict[str, Any]]:
        """Return the calendar for a week relative to the portal's current
        week.

        ``0`` is this week and ``1`` is next week. The portal navigates from
        the first date in the current calendar by multiples of seven days.
        """
        if isinstance(offset, bool) or not isinstance(offset, int):
            raise TypeError("offset must be an integer")
        if offset == 0:
            return self._calendar("", 0)
        current = self._calendar("", 0)
        if not current:
            raise ProtocolError(
                "current week has no first date for navigation"
            )
        first_date = current[0].get("DayDate")
        self._validate_date(first_date)
        return self._calendar(first_date, 7 * offset)

    def this_week_food_list(self) -> list[dict[str, Any]]:
        return self._food_list(self.get_week())

    def next_week_food_list(self) -> list[dict[str, Any]]:
        return self._food_list(self.get_week(1))

    def get_reserved_food(
        self, from_date: str, to_date: str
    ) -> list[dict[str, Any]]:
        """Read the reservation ledger for inclusive Jalali dates
        YYYY/MM/DD.
        """
        self._validate_date(from_date)
        self._validate_date(to_date)
        if from_date > to_date:
            raise ValueError("from_date must not be after to_date")
        data = self._get(
            "api/v0/Reservation",
            params={"fromdate": from_date, "todate": to_date},
        )
        return self._records(data, "reservation ledger")

    def reserved_food_this_week(self) -> list[dict[str, Any]]:
        return self._reserved_for_week(self.get_week())

    def reserved_food_next_week(self) -> list[dict[str, Any]]:
        return self._reserved_for_week(self.get_week(1))

    def reserve_food(
        self,
        day_date: str,
        meal_id: int,
        food_id: int,
        self_id: int,
        *,
        max_price_riyal: int,
        week: int = 1,
    ) -> dict[str, Any]:
        """Reserve one subsidized portion; return the server's item response.

        Checks the current ledger first and verifies it after POST. A transport
        error or an unverified success raises ReservationUncertain. Do not
        blindly retry that error: read the ledger on the next scheduled pass.
        """
        self._validate_date(day_date)
        if (
            not isinstance(max_price_riyal, int)
            or isinstance(max_price_riyal, bool)
            or max_price_riyal < 0
        ):
            raise ValueError("a nonnegative max_price_riyal is required")
        days = self.get_week(week)
        matches = [
            (di, mi, day, meal)
            for di, day in enumerate(days)
            for mi, meal in enumerate(day["Meals"])
            if day["DayDate"] == day_date and meal.get("MealId") == meal_id
        ]
        if len(matches) != 1:
            raise ValueError("day and meal not found in the selected week")
        di, mi, day, meal = matches[0]
        if meal.get("MealState") != 0:
            raise PGUError(f"meal is not open: {meal.get('MealStateTitle')}")
        if meal.get("LastReserved") or self._meal_reservations(
            day_date, meal_id
        ):
            raise PGUError(
                "a reservation already exists for this day and meal"
            )
        foods = [
            f for f in meal.get("FoodMenu", []) if f.get("FoodId") == food_id
        ]
        if len(foods) != 1:
            raise ValueError("food is not offered for this meal")
        food = foods[0]
        halls = [
            h for h in food.get("SelfMenu", []) if h.get("SelfId") == self_id
        ]
        if len(halls) != 1:
            raise ValueError("food is not offered at that dining hall")
        hall = halls[0]
        limits = [
            x
            for x in meal.get("FoodCountLimit", [])
            if x.get("FoodType") == food.get("FoodType")
            and x.get("PriceType") == 2
        ]
        if not limits or limits[0].get("MaxCount", 0) < 1:
            raise PGUError("subsidized reservation limit is unavailable")
        price, subsidy = hall.get("Price"), hall.get("Yarane")
        if not all(
            isinstance(x, int) and not isinstance(x, bool)
            for x in (price, subsidy)
        ):
            raise ProtocolError("menu is missing integer price or subsidy")
        payable = price - subsidy
        if payable < 0 or payable > max_price_riyal:
            raise PGUError("payable price is outside the configured limit")
        if self.wallet_balance() < payable:
            raise PGUError("wallet balance is below the payable price")
        item = {
            "Row": 1,
            "Id": meal["Id"],
            "Date": meal["Date"],
            "MealId": meal_id,
            "FoodId": food_id,
            "FoodName": food["FoodName"],
            "SelfId": self_id,
            "LastCounts": 0,
            "Counts": 1,
            "Price": payable,
            "SobsidPrice": subsidy,
            "PriceType": 2,
            "State": 0,
            "Type": food["FoodType"],
            "OP": 1,
            "OpCategory": 1,
            "Provider": 1,
            "Saved": 0,
            "MealName": meal["MealName"],
            "DayName": day["DayTitle"],
            "SelfName": hall["SelfName"],
            "DayIndex": di,
            "MealIndex": mi,
        }
        url = urljoin(self.base_url, "api/v0/Reservation")
        try:
            response = self.session.post(
                url, json=[item], timeout=self.timeout
            )
            response.raise_for_status()
            result = response.json()
        except (requests.RequestException, ValueError) as exc:
            raise ReservationUncertain(
                "reservation response was not received or understood"
            ) from exc
        if (
            not isinstance(result, list)
            or len(result) != 1
            or not isinstance(result[0], dict)
        ):
            raise ReservationUncertain(
                "reservation response has an unexpected shape"
            )
        outcome = result[0]
        if outcome.get("StateCode") != 0:
            return outcome
        try:
            confirmed = self._meal_reservations(day_date, meal_id)
        except PGUError as exc:
            raise ReservationUncertain(
                "reservation response succeeded but ledger verification failed"
            ) from exc
        if not any(
            r.get("FoodID") == food_id
            and r.get("SelfID") == self_id
            and r.get("Count", 0) >= 1
            and not r.get("IsDeleted")
            for r in confirmed
        ):
            raise ReservationUncertain(
                "reservation response succeeded but ledger is not yet "
                "confirmed"
            )
        return outcome

    def _meal_reservations(
        self, day_date: str, meal_id: int
    ) -> list[dict[str, Any]]:
        return [
            r
            for r in self.get_reserved_food(day_date, day_date)
            if r.get("MealID") == meal_id
            and r.get("Count", 0) > 0
            and not r.get("IsDeleted")
            and r.get("State") in (1, 2)
        ]

    def _reserved_for_week(
        self, days: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        if not days:
            return []
        first, last = days[0].get("DayDate"), days[-1].get("DayDate")
        self._validate_date(first)
        self._validate_date(last)
        return self.get_reserved_food(first, last)

    def _calendar(
        self, last_date: str, navigation: int
    ) -> list[dict[str, Any]]:
        data = self._get(
            "api/v0/Reservation",
            params={"lastdate": last_date, "navigation": navigation},
        )
        days = self._records(data, "calendar")
        for day in days:
            if "DayDate" not in day or not isinstance(day.get("Meals"), list):
                raise ProtocolError("calendar day is missing DayDate or Meals")
        return days

    @staticmethod
    def _food_list(days: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Flatten meals, foods and dining halls; retain prices and state."""
        offers: list[dict[str, Any]] = []
        for day in days:
            for meal in day["Meals"]:
                for food in meal.get("FoodMenu", []):
                    for dining_hall in food.get("SelfMenu", []):
                        price = dining_hall.get("Price")
                        subsidy = dining_hall.get("Yarane")
                        offers.append(
                            {
                                "DayDate": day["DayDate"],
                                "DayTitle": day.get("DayTitle"),
                                "MealId": meal.get("MealId"),
                                "MealName": meal.get("MealName"),
                                "MealState": meal.get("MealState"),
                                "MealStateTitle": meal.get("MealStateTitle"),
                                "FoodId": food.get("FoodId"),
                                "FoodName": food.get("FoodName"),
                                "FoodType": food.get("FoodType"),
                                "SelfId": dining_hall.get("SelfId"),
                                "SelfName": dining_hall.get("SelfName"),
                                "Price": price,
                                "Yarane": subsidy,
                                "SubsidizedPrice": (
                                    price - subsidy
                                    if isinstance(price, (int, float))
                                    and isinstance(subsidy, (int, float))
                                    else None
                                ),
                                "ShowPrice": dining_hall.get("ShowPrice"),
                                "MaxReserveCount": dining_hall.get(
                                    "MaxReserveCount"
                                ),
                            }
                        )
        return offers

    def _get(
        self, path: str, *, params: Mapping[str, Any] | None = None
    ) -> Any:
        url = urljoin(self.base_url, path)
        try:
            response = self.session.get(
                url, params=params, timeout=self.timeout
            )
            response.raise_for_status()
        except requests.HTTPError as exc:
            if exc.response is not None and exc.response.status_code in (
                401,
                403,
            ):
                raise AuthenticationError(
                    "the portal rejected the authenticated session"
                ) from exc
            raise PGUError(f"GET {path} failed: {exc}") from exc
        except requests.RequestException as exc:
            raise PGUError(f"GET {path} failed: {exc}") from exc
        if urlsplit(response.url).netloc != urlsplit(self.base_url).netloc:
            raise AuthenticationError(
                "the portal redirected to a different login origin"
            )
        content_type = response.headers.get("Content-Type", "").lower()
        if "html" in content_type:
            raise AuthenticationError(
                "the portal returned a login page instead of API data"
            )
        try:
            return response.json()
        except ValueError as exc:
            raise AuthenticationError(
                "the portal did not return JSON; the session may have expired"
            ) from exc

    @staticmethod
    def _records(data: Any, label: str) -> list[dict[str, Any]]:
        if not isinstance(data, list) or not all(
            isinstance(item, dict) for item in data
        ):
            raise ProtocolError(
                f"{label} API did not return a list of objects"
            )
        return data

    @staticmethod
    def _validate_date(value: Any) -> None:
        if not isinstance(value, str) or not _JALALI_DATE.fullmatch(value):
            raise ValueError("date must be a Jalali date in YYYY/MM/DD format")
