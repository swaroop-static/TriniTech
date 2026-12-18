# Migrations

Every `.sql` file here is a one-time, ordered schema change, applied
automatically on startup by `app/db.py`'s `init_db()`. Replaces what used to
be a single hardcoded `CREATE TABLE IF NOT EXISTS` script run fresh every
time -- fine before any real student data existed (every schema change so
far was handled by deleting `app.db` and reseeding), not an option once a
real pilot's data is live in it.

## How it works

- `schema_migrations(version INTEGER PRIMARY KEY, applied_at TEXT)` tracks
  which migrations have already run against a given `app.db`.
- On startup, `init_db()` looks at every `NNNN_description.sql` file here,
  in numeric order, and runs (in one transaction each) whichever ones aren't
  already recorded in `schema_migrations`.
- `0001_initial.sql` is the schema as it stood when this system was
  introduced -- equivalent to the old hardcoded script, so a brand-new
  `app.db` and an existing one that's never seen a migration before both
  end up in the same state.

## Writing a new migration

1. Add `migrations/000N_short_description.sql`, `N` = next unused number.
2. Write it to be safe against a database that already has some rows in it
   -- `ALTER TABLE x ADD COLUMN y ...`, not `DROP TABLE`/recreate, unless the
   data really is meant to be discarded.
3. SQLite's `ALTER TABLE` can't do everything (no `DROP COLUMN` before
   3.35, no changing a column's type) -- for anything that restrictive, the
   usual SQLite pattern is: create a new table with the right shape, copy
   the data across, drop the old table, rename the new one into place. Do
   that explicitly in the migration file rather than reaching for a shortcut
   that silently drops data.
4. Test it against a copy of a real `app.db` with actual rows in it before
   it ever runs against the live one -- `schema_migrations` records that it
   ran the moment it completes without raising, so a migration that "ran"
   but did the wrong thing doesn't get a second chance to be retried cleanly.
