# Aiogram Telegram Integration Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the custom Telegram HTTP client and polling loop with aiogram 3 while preserving the bot's commands, menus, booking flow, and database.

**Architecture:** Aiogram owns long polling and typed message/callback routing. A small outbound adapter queues the existing synchronous bot logic's send/delete/answer actions and flushes them through aiogram's `Bot` API. A single asyncio task runs the existing periodic reservation checks alongside polling. uv owns dependency locking and installation.

**Tech Stack:** Python 3.10+, aiogram 3, uv, asyncio, SQLite, existing synchronous PGU client.

**Spec:** `docs/superpowers/specs/2026-12-05-aiogram-telegram-design.md`

## Global Constraints

- Keep `requires-python = ">=3.10"`; resolve aiogram versions compatible with that supported range in `uv.lock`.
- Preserve the current environment variable names and default retry interval of `600` seconds.
- Keep the SQLite schema and existing private-chat, credential handling, food priority, and reservation rules unchanged.
- Do not add or run tests for this task; validation is limited to source/lockfile review and non-test static checks.

## Review Focus

- Group chats must remain ignored for both messages and callback queries; inspect both typed handlers.
- Username, password, and OTP messages must still trigger deletion requests before their content is processed.
- Stale or malformed callback data must not change another meal's preferences; inspect callback normalization and existing validation.
- A failed reservation check must still alert once per distinct error and leave the scheduled loop alive.
- Shutdown must cancel the recurring check task and close the aiogram Bot session.

---

### Task 1: Replace Telegram transport and polling

**Files:**
- Modify: `food_reserver/bot.py`

**Interfaces:**
- `AiogramTelegram.send(chat: int, text: str, keyboard: list[list[dict[str, str]]] | None = None) -> None` queues a `sendMessage` action.
- `AiogramTelegram.call(method: str, **params: Any) -> None` queues the existing `deleteMessage` and `answerCallbackQuery` actions.
- `AiogramTelegram.flush(bot: aiogram.Bot) -> None` asynchronously drains queued actions through aiogram methods and converts inline-keyboard dictionaries to aiogram markup.
- Aiogram runtime handlers call typed `ReservationBot.handle_message(Message)` and `handle_callback(CallbackQuery)` entry points directly; the synchronous `handle(dict)` remains a compatibility adapter for in-process callers.
- `ReservationBot.run() -> None` becomes an async coroutine that starts one `Dispatcher` poller and one recurring reservation task; `main()` owns it with `asyncio.run`.

- [x] Remove the custom requests-based Telegram HTTP calls and `getUpdates` loop; add aiogram `Bot`, `Dispatcher`, typed handlers, native polling, and clean session shutdown.
- [x] Move periodic checks into one asyncio task; preserve the current retry interval and per-user error handling, flushing queued Telegram actions after each check.
- [x] Retain the synchronous domain `handle` and reservation methods so SQLite, PGU behavior, and current callers remain compatible.
- [x] Inspect each Review Focus case against the resulting handlers and lifecycle code.

### Task 2: Declare aiogram and switch package management to uv

**Files:**
- Modify: `pyproject.toml`
- Create: `uv.lock`
- Delete: `poetry.lock`
- Modify: `Dockerfile`
- Preserve: `README.md` (concurrent workspace draft)

**Interfaces:**
- `pyproject.toml` declares `aiogram>=3,<4`; `uv.lock` is the canonical lock and remains compatible with Python `>=3.10`.
- The Dockerfile uses a pinned uv binary and installs with `uv sync --locked`; the existing script and environment variables are unchanged.

- [x] Add the aiogram 3 dependency, resolve `uv.lock`, and remove the Poetry lock.
- [x] Update the Dockerfile to install from `uv.lock` with `uv sync --locked`.
- [ ] Update the README to describe aiogram long polling. Deferred because the README was replaced by a concurrent workspace edit; preserve that draft.
- [x] Review the final source and lockfile diff; run only non-test static checks such as `git diff --check`.
