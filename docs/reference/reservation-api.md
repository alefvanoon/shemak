# Food reservation API findings

Inspected on 1405/09/10 using the signed-in PGU portal, its
`/Modules/_usercontrollers.js` and `/Modules/_services.js` scripts, and live
read-only calls. This documents the food and wallet operations requested for
the client; it is not an inventory of every controller on the site.

## Verified read API

The shared service constructs `../api/v0/{controller}` for ordinary GET and
POST, and `../api/v1/{controller}/{action}` for named actions. Relative URLs
resolve against `https://self.pgu.ac.ir/`.

| Purpose | Request | Result |
| --- | --- | --- |
| Wallet balance | `GET /api/v0/Credit` | JSON integer in rial; live response was `400000` after the test cancellation. |
| This week's calendar and menu | `GET /api/v0/Reservation?lastdate=&navigation=0` | Seven day objects, each with `Meals`, `FoodMenu`, `SelfMenu`, and `LastReserved`. The verified week was 1405/09/07–1405/09/13. |
| Next week's calendar and menu | `GET /api/v0/Reservation?lastdate=1405%2F09%2F07&navigation=7` | Seven day objects for 1405/09/14–1405/09/20. Use the first `DayDate` from the current response as `lastdate`, not a fixed date. |
| This week's reservation ledger | `GET /api/v0/Reservation?fromdate=1405%2F09%2F07&todate=1405%2F09%2F13` | Array of reservation records. Dates should come from the corresponding week response. |
| Next week's reservation ledger | `GET /api/v0/Reservation?fromdate=1405%2F09%2F14&todate=1405%2F09%2F20` | Live response held four records after the chicken cancellation. |

The date-range route is used by `ReservedListCtrl`; its records include `Date`,
`MealName`, `FoodName`, `SelfName`, `Count`, `Price`, `State`, `ReserveId` and
`ReserveNumber`. The calendar's `LastReserved` is a second view of current
reservations and also contains the identifiers the reservation editor needs.

`MaxReserveCount` in a `SelfMenu` item is not a reliable live remaining-capacity
count. A food can appear in the menu even when the final reservation is rejected.

## Authentication

The application redirects an unauthenticated visit to an identity challenge
such as `/identity/login?signin=...`. Visiting `/identity/login` without its
challenge displays an error. A signed-out browser showed a standard HTML form
with `method=post`, `action=/identity/login?signin=...`, fields `username`,
`password`, and hidden `idsrv.xsrf`. The HTML `script#modelJson` contains
`loginUrl` and `antiForgery: {name, value}`; the client should GET `/` first
to obtain a fresh challenge and cookie, then POST the credentials and token to
its `loginUrl`. It must check the final authenticated credit endpoint.

The page's JavaScript checks `GET /api/v0/Captcha?isactive=wehavecaptcha`.
If CAPTCHA is enabled, the library stops and the user should sign in in a
browser. After a successful credential POST, the portal returns an HTML page
titled `Submit this form` with hidden OIDC response fields. Its
`app.FormPostResponse.js` script submits those fields to the same-origin
callback. The Python client now posts that form before checking the credit
endpoint. A live password login and credit check succeeded through the Python
client on 2026-12-01; the OTP exchange remains unverified. The client also
accepts an existing user-owned browser session cookie and validates it.

For two-factor login, the page recognizes an `errorMessage` beginning with
`2FA`/`W2FA`, then submits the four digits as `password=OTP_####` with the
challenge's username and anti-forgery token.

The authenticated app has `/Home/Logout` and `GET /api/v0/Authentication` for
login information; the latter is not a credential exchange. No secret values
are recorded in this note.

## Client calls

| Purpose | Client call | Observed behavior |
| --- | --- | --- |
| Load calendar | `GetDataByParam("Reservation", { params: { lastdate, navigation } })` | Initial call uses `lastdate=""`, `navigation=0`. Next week uses the first displayed `DayDate` as `lastdate` and `navigation=7`. |
| Commit meal changes | `SaveData("Reservation", listfoods)` | Used for both booking and cancellation. The list includes the entries for the selected day and meal, including existing reservations. |
| Fetch food details | `PostDataByAction("Reservation", "GetFoodWithGramazh", { mealId, foodId, selfId, date })` | `date` comes from `MiladiDayDate`. |
| Change dining hall | `PostDataByAction("ChangeReserveSelf", "Insert", change)` | Separate operation on an existing reservation. |

`GetDataByParam` is GET against `/api/v0/{controller}`; `SaveData` is POST
against the same URL. `PostDataByAction` is POST against
`/api/v1/{controller}/{action}`. These mappings were read from `_services.js`.

## Calendar response used by the client

The calendar response is an array of days. Each day supplies `DayDate`,
`DayTitle`, and `Meals`. Each meal supplies `Id`, `Date`, `MealId`, `MealName`,
`FoodMenu`, `FoodCountLimit`, and `LastReserved`. Food choices supply `FoodId`,
`FoodName`, `FoodType`, and `SelfMenu`. Dining hall choices supply `SelfId`,
`SelfName`, `Price`, `Yarane`, `ShowPrice`, and `MaxReserveCount`.

The client reconstructs existing cart entries from `LastReserved`. In
particular, it carries the existing `ReserveId`, `ReserveNumber`, `Count`,
`PriceType`, `ReserveState`, and `Op` into the next commit.

## Commit payload

Selecting a new meal adds an entry locally. The browser sends the entry only
after **تایید نهایی سبد خرید**. Relevant fields are shown below. The server
also receives display and client tracking fields, so a direct API client must
preserve the complete shape returned or created by the site.

```json
{
  "Row": 1,
  "Id": "meal Id from calendar",
  "Date": "day date from meal",
  "MealId": "meal identifier",
  "FoodId": "food identifier",
  "SelfId": "dining hall identifier",
  "LastCounts": 0,
  "Counts": 1,
  "Price": "selected dining hall Price minus Yarane",
  "SobsidPrice": "selected dining hall Yarane",
  "PriceType": 2,
  "State": 0,
  "Type": "food FoodType",
  "OP": 1,
  "OpCategory": 1,
  "Provider": 1,
  "Saved": 0,
  "DayIndex": "index in calendar response",
  "MealIndex": "index in that day's Meals"
}
```

The client uses `PriceType=2` for a subsidized selection and subtracts
`Yarane` from `Price`. `ShowPrice` is displayed in the food selector and can
be much higher than the payable cart amount. On the observed Wednesday,
the chicken selector showed 3,700,000 rial and the cart charged 350,000 rial.

For cancellation, the client loads the existing reservation with
`Counts=LastCounts` and its server identifiers. Clicking the minus control
changes `Counts` to zero, sets `Saved=0` and `OP=1`, and enables the same final
commit button. The user must commit that pending removal.

## Response and verification

The commit returns an array. The client examines each item's `StateCode`,
`StateMessage`, `State`, `Count`, `Price`, `PriceType`, `ReserveNumber`, and
other fields. `StateCode=0` is handled as a successful reservation update.
`StateCode=4` is handled as a removal. Other codes are shown through a short
toast using the server's `StateMessage`. The exact code and message for an
exhausted food capacity have not been captured.

The client also has local per-food-type limits in `FoodCountLimit`, split by
`PriceType`. These do not prove that the server still has portions available.
The final commit response and a fresh calendar/confirmed-reservations read are
the authoritative checks. A failed commit should not be retried without
checking the current reservation first.

The Python `reserve_food` method follows this POST shape for one subsidized
portion, with a caller-provided maximum payable price. It checks the existing
ledger before POST and verifies a successful response against the ledger.
This direct Python POST has not been live tested. The Telegram bot is disabled
until a user explicitly selects wanted foods, sets a price cap, and uses
`/resume`.

## Reversible live test

One Wednesday 1405/09/18 chicken lunch at سلف سرویس پسران was committed for
350,000 rial. It appeared in the confirmed reservations list with a reservation
code. The minus control and final commit then cancelled it. The list returned
from five confirmed meals to four, and the wallet returned to 400,000 rial.
The test reservation code is omitted from this note.
