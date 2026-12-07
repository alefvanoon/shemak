# Aiogram Telegram Integration Design

## Intent

Replace the bot's hand-written Telegram HTTP client and update polling loop with aiogram, while keeping the PGU reservation workflow and user experience intact.

## Goals

- Use aiogram 3 for Telegram polling, message and callback routing, and Bot API calls.
- Preserve existing commands, inline food and priority menus, private-chat restriction, account and OTP flow, reservation checks, and SQLite data.
- Add aiogram to the declared dependencies and use uv for dependency locking and installation.
- Keep the package's declared Python 3.10 minimum supported by the resolved dependency.

## Non-goals

- Rewrite the PGU HTTP client or change its synchronous behavior.
- Change reservation rules, messages, database schema, or configuration names.
- Add webhooks or multiple bot workers.

## Constraints and calls

- Use aiogram 3's `Dispatcher` and native long polling. Aiogram will manage the Telegram update offset; the existing `telegram_offset` metadata helpers and custom retry loop can be removed.
- Use `uv.lock` as the single dependency lockfile and `uv sync` for container installation; remove the Poetry lockfile.
- Keep the existing synchronous reservation and SQLite operations. The polling integration will call them in the same serialized process as today.
- Build inline keyboards with aiogram types and use typed `Message` and `CallbackQuery` update handlers.
- Keep Python support at `>=3.10`; choose a compatible aiogram 3 dependency range and lock its resolution.

## Approaches

1. **Native aiogram dispatcher and polling (selected):** Register message and callback handlers with aiogram, use its Bot API methods and `Dispatcher.start_polling`, and run the periodic reservation checks alongside polling. This removes the custom Telegram protocol code and follows aiogram's standard application model.
2. **Aiogram API calls inside the existing polling loop:** Keep manual `get_updates` and the SQLite offset, but route updates through aiogram and send requests with `Bot`. This preserves the explicit offset checkpoint but leaves most of the custom polling machinery in place.

The native dispatcher is selected because the requested migration is to aiogram and no external requirement depends on the stored Telegram offset. The booking ledger continues to guard reservation attempts after restart.

## Implementation outline

- Replace the custom `Telegram` requests wrapper and `ReservationBot.handle` dictionary update parser with aiogram `Bot`, `Dispatcher`, typed handlers, and aiogram inline keyboard markup.
- Preserve the existing domain behavior in `ReservationBot`, including credential-message deletion, callback validation, user-facing errors, and periodic checks.
- Run periodic checks in an asyncio task while the dispatcher polls; close the aiogram Bot session cleanly on shutdown.
- Update `pyproject.toml`, `uv.lock`, and the Dockerfile to use uv. The README runtime note was deferred because the workspace's current README draft was changed during implementation and was preserved.

## Review points

- Async Telegram calls must not lose queued updates or skip cleanup of the Bot session.
- Polling and the recurring reservation task must not run as separate competing pollers.
- Existing database contents remain compatible; the unused offset metadata may remain harmlessly in existing databases.
