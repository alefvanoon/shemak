# Multi-meal Checks and Per-meal Priorities Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [x]`) syntax for tracking.

**Goal:** Add opt-in `/meal all` checks with a separate wanted-food list and priority order for breakfast, lunch, and dinner.

**Architecture:** Extend the SQLite preferences key with meal ID and migrate existing preferences into each user's currently selected meal. Keep `users.meal_id` as 1/2/3 for one meal and use 0 for all. Scope commands and callbacks to a meal, then have `check_user` apply each meal's preferences independently while retaining existing reservation guards.

**Tech Stack:** Python 3.12, SQLite, `unittest`, existing Telegram inline keyboards and PGU client.

**Spec:** `docs/superpowers/specs/2026-12-01-multi-meal-priorities-design.md`

## Global Constraints

- Preserve single-meal behavior and require `/meal all` for multi-meal checks.
- Migrate existing preferences into the user's currently selected meal, preserving order.
- Keep one shared target week and one max-price cap applied per meal.
- Keep existing pause/resume, duplicate-reservation, and uncertain-submission protections.
- Do not add independent price limits, weeks, or account credentials per meal.

## Review Focus

- Existing SQLite databases with the old preference schema retain their food order under their configured meal; cover in Task 1 migration test.
- Empty, invalid, or missing meal arguments never edit the wrong list; cover in Task 2 command tests.
- Old single-meal checks still use the right foods and do not change meal selection; cover in Task 3 regression tests.
- All mode never uses another meal's food preferences and observes existing ledger and price checks; cover in Task 3 multi-meal test.
- Paused users cannot book in all mode; cover in Task 3 paused check test.

---

### Task 1: Meal-scoped preference storage and migration

**Files:**
- Modify: `food_reserver/bot.py` (`BotStore` schema and preference methods)
- Test: `tests/test_reservations.py`

**Interfaces:**
- `preferences(chat: int, meal_id: int) -> list[sqlite3.Row]`
- `toggle(chat: int, meal_id: int, food_id: int) -> None`
- `move(chat: int, meal_id: int, food_id: int, direction: int) -> None`
- `has_preferences(chat: int) -> bool`

- [x] **Step 1: Write a failing migration test**

Create a database using the current `users` and legacy `(chat_id, food_id, priority)` `preferences` schema. Insert an ordered list for a user whose `meal_id` is 3. After constructing `BotStore`, assert the list is available for meal 3 in the same order and is empty for meals 1 and 2. Also assert that toggling/reordering one meal leaves other meals' lists untouched, and `has_preferences` succeeds if any meal has a selection.

- [x] **Step 2: Run the migration test and verify it fails**

Run: `python -m unittest discover -s tests -p test_reservations.py -v`
Expected: FAIL because preferences are not meal-scoped yet.

- [x] **Step 3: Implement schema migration and meal-scoped store methods**

Rebuild legacy `preferences` as `(chat_id, meal_id, food_id, priority)` with primary key `(chat_id, meal_id, food_id)`. Copy legacy rows using `users.meal_id`; keep existing order. Implement the four interfaces above; `move` reorders only the specified meal.

- [x] **Step 4: Run the store tests**

Expected: all store tests pass; legacy order is unchanged and no other meal inherits the old list.

### Task 2: Meal selection and meal-scoped food controls

**Files:**
- Modify: `food_reserver/bot.py` (help, `/meal`, `/foods`, `/priority`, callback routing, `/status`)
- Test: `tests/test_reservations.py`

**Interfaces:**
- `foods_page(chat: int, meal_id: int, page: int = 0) -> None`
- `priority_page(chat: int, meal_id: int) -> None`
- Commands: `/meal breakfast|lunch|dinner|all`, `/foods [breakfast|lunch|dinner]`, `/priority [breakfast|lunch|dinner]`.

- [x] **Step 1: Write failing command tests**

Assert `/meal all` stores 0 and confirms all-meal mode; `/meal <single meal>` still stores 1/2/3. In all mode, bare `/foods` and `/priority` must request a meal argument. With a valid meal argument, rendered selections and callback data must retain that meal ID. An invalid meal name must not change the mode or any preference list.

- [x] **Step 2: Run the command tests and verify they fail**

Run: `python -m unittest discover -s tests -p test_reservations.py -v`
Expected: FAIL for all mode and meal-scoped controls.

- [x] **Step 3: Implement scoped commands and callbacks**

Route toggle, page, and reorder callbacks with their meal ID; update help and status text. Preserve bare `/foods` and `/priority` for existing single-meal mode. Invalid meal names must not mutate settings or preference lists.

- [x] **Step 4: Run command tests**

Expected: selected meals and callbacks always address only the named meal.

### Task 3: Check selected or all meals with independent priorities

**Files:**
- Modify: `food_reserver/bot.py` (`/resume` guard and `check_user`)
- Test: `tests/test_reservations.py`

**Interfaces:**
- `BotStore.has_preferences(chat)` from Task 1 is used by `/resume`.
- `check_user(chat)` uses meal IDs `[1, 2, 3]` when stored `meal_id` is 0, otherwise only the stored ID.

- [x] **Step 1: Write failing check tests**

Use a week fixture containing breakfast, lunch, and dinner with distinct foods. Configure distinct per-meal priorities and assert all mode attempts only each meal's own preferred foods. Add assertions that existing single-meal mode still processes only that meal and paused `/check` makes no reservation call.

- [x] **Step 2: Run the check tests and verify they fail**

Run: `python -m unittest discover -s tests -p test_reservations.py -v`
Expected: FAIL because `check_user` currently uses one meal and one shared preference list.

- [x] **Step 3: Implement all-meal iteration**

Fetch the selected week and reservation ledger once, then evaluate each selected meal against its own ordered preferences. Retain the current open-meal, existing-reservation, subsidy, max-price, uncertain-submission, and post-booking verification checks. Update `/resume` to accept any nonempty meal-scoped preferences.

- [x] **Step 4: Run check tests**

Expected: existing single-meal behavior and all-meal isolation tests pass; paused users still cannot book.

### Task 4: Full verification and command documentation

**Files:**
- Modify: `README.md`
- Test: `tests/test_reservations.py`

- [x] **Step 1: Document the all-meal and per-meal setup commands**

Document `/meal all`, `/foods <meal>`, and `/priority <meal>`, and state that all mode may book one meal per date for each of the three meal types.

- [x] **Step 2: Run the complete test suite and whitespace check**

Run: `python -m unittest discover -s tests -v`
Run: `git diff --check`
Expected: all tests pass and no whitespace errors are reported.
