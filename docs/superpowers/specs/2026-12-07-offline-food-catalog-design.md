# Offline Food Catalog Design

## Intent

Let users browse and prioritize foods saved in SQLite without requiring a
PGU login or menu refresh when they run `/foods`.

## Current behavior

`BotStore.catalog()` stores food IDs and names from PGU calendars in the
SQLite `foods` table. Successful account login already fetches the current and
next menus and upserts their foods. `/foods` also refreshes the catalog, so a
failed login or menu request reaches aiogram's generic command error handler
before cached foods can be displayed.

## Chosen approach

Keep successful-login catalog refreshes as they are; they upsert new food IDs
and names without removing cached entries. Make `/foods` render only the SQLite
catalog, with no login or network request. If the cache is empty, explain that
a successful login is needed to load foods initially.

## Alternatives considered

- Seed a static catalog: the repository has no authoritative list of PGU food
  IDs and names, so seeded entries could be invalid or stale.

## Scope and constraints

- No schema change or static seed data; existing food rows remain the cache.
- New foods are discovered and stored after successful login and menu fetches.
- Food selection and priority continue to use existing per-meal SQLite rows.
- Reservation behavior still requires a valid PGU account.
