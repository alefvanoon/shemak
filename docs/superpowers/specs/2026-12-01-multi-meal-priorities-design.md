# Multi-meal checks and per-meal priorities

**Status:** Approved

## Intent

Let a user opt in to checking breakfast, lunch, and dinner in each manual or scheduled reservation check, while choosing a different wanted-food list and priority order for each meal.

## Approaches

1. Check all three meals by default. This is simple, but could unexpectedly place up to three bookings per day.
2. Keep the existing single-meal mode and add `/meal all`. This is explicit and preserves current behavior. **Selected by the user.**
3. Keep one shared wanted-food list. This cannot express the requested per-meal priorities.

## Proposed behavior

- `/meal breakfast`, `/meal lunch`, and `/meal dinner` continue to select one meal.
- `/meal all` opts in to checking all three meals in `/check` and scheduled checks.
- Store wanted foods and their order separately for each meal. Add `/foods <meal>` and `/priority <meal>` to edit the list for a specific meal. Bare `/foods` and `/priority` continue to use the selected meal in single-meal mode; in `all` mode they explain that a meal name is required.
- In all mode, process breakfast, lunch, and dinner independently. Preserve existing duplicate-reservation checks, availability checks, preferred-food order, and max-price guard. The max-price setting remains a per-meal cap shared across meals.
- A check can make up to one booking per date for each selected meal. `/meal all` can therefore make up to three bookings per date when eligible meals are available.
- `/status` reports `all` or the selected meal. `/help` documents the new command forms.

## Storage migration

Add the meal ID to each preference and make `(chat_id, meal_id, food_id)` its key. On startup, migrate existing preference rows into each user's currently selected meal, preserving their existing order. Other meals start with no selected foods. Existing users retain their current single-meal setting and are not switched to all mode.

## Scope and constraints

- Keep week selection, max-price setting, account handling, reservation protocol, and pause/resume behavior unchanged.
- Require the existing `/resume` opt-in before manual or scheduled checks can reserve.
- Do not add independent price limits, weeks, or account credentials per meal.
- Add tests for migration, meal-scoped food selection and reordering, single-meal compatibility, all-meal scanning, and reservation limits/duplicate checks.

## Risks

All mode increases the maximum number of bookings and API calls. The explicit opt-in and existing per-meal safety checks limit accidental bookings; users should configure each meal's wanted-food list before resuming.
