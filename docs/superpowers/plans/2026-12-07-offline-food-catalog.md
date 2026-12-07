# Offline Food Catalog Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let `/foods` show cached SQLite foods without a PGU request, while successful logins keep adding newly seen foods to the catalog.

**Architecture:** Keep `BotStore.catalog()` and its upsert behavior. Keep the existing successful-login refresh of current and next menus. Remove the `/foods` refresh so browsing uses the database only, and clarify the empty-cache response.

**Tech Stack:** Python 3.10+, SQLite, aiogram 3.

**Spec:** `docs/superpowers/specs/2026-12-07-offline-food-catalog-design.md`

## Global Constraints

- Keep the existing `foods` SQLite table and `BotStore.catalog()` upsert behavior.
- `/foods` must not require PGU credentials or network access.
- Successful account login must continue to refresh current and next menus.
- Do not add a static catalog, change the schema, or change reservation rules.

## Review Focus

- A successful login still stores foods from both fetched weeks.
- A failed login leaves cached rows available to `/foods`.
- `/foods` works without a saved account when the cache is populated.
- An empty catalog gives a clear first-login explanation.
- Pagination and preference callbacks keep using the same food IDs.

---

### Task 1: Serve the cached catalog

**Files:**
- Modify: `food_reserver/bot.py` (`ReservationBot._handle_message`, `/foods` branch)
- Modify: `food_reserver/bot.py` (`ReservationBot.foods_page`, empty-catalog message)

**Interfaces:**
- Existing `BotStore.catalog(days)` stores or updates each food ID and name.
- Existing `_finish_account()` calls `refresh_catalog()` after successful login.
- Existing `foods_page(chat, meal_id)` reads `BotStore.foods()` and renders that catalog.

- [x] Remove the `/foods` call to `refresh_catalog()` so `/foods` reads the SQLite cache only.
- [x] Change the empty-catalog response to explain that a successful login loads the initial catalog.
- [x] Confirm the successful-login flow still refreshes current and next menus, and those foods are upserted into SQLite.
- [x] Run `black --check --line-length 79 food_reserver/bot.py`, `pycodestyle food_reserver/bot.py`, and `git diff --check`.
