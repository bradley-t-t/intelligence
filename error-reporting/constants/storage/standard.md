# Storage Standard

One standard for every database the owner runs and the code that reads it. Storage Upkeep counts what breaks it each night, `~/.claude/hooks/storage-door.py` refuses a table change that breaks it, and the shared landing check refuses a new query that reads whole rows. `storage.json` lists every store and every exemption, each with its reason.

## Shape

- **name**: tables and columns are snake_case. A new table's name is plural.
- **primary_key**: every table has one. A new table uses `id uuid primary key default gen_random_uuid()`, or a natural key where one exists.
- **created_at**: every table has a time column that defaults to `now()`. A new table calls it `created_at timestamptz not null default now()`.
- **updated_at**: a table whose rows are edited has `updated_at timestamptz`, kept by a trigger or by every write.
- **timestamptz**: times are `timestamptz`, never `timestamp`.
- **jsonb**: documents are `jsonb`, never `json`.
- **money**: money is `numeric` or whole cents, never `real` or `double precision`.
- **rls**: every public Supabase table has row level security on.

## Speed

- **fk_index**: every foreign key has an index that starts with its columns, named `<table>_<columns>_idx`.
- **slow_query**: no query an app runs 50 times a day or more averages over 100 ms.
- **whole_rows**: code names the columns it needs. A query for every column counts as a fault once its table holds 1,000 rows or 1 MB; the door refuses any new one.

## Life

- **dead_table**: a table that is empty, has had no write for 90 days, and that no code, function, view or foreign key names. It moves to the `retired` schema with its definition saved, comes back if anything asks for it, and is dropped after 30 days.
- **dead_index**: an index no query has used for 90 days. It is dropped with its definition saved. Unique indexes and foreign key indexes stay.
- **uncapped**: a table over 100 MB with no retention listed in `storage.json`.
- **idle_database**: a database with no write in 90 days. A person decides.
- **empty_bucket**: a file bucket over 90 days old that holds nothing and that no code names. A person decides.
- **unlisted**: a database that is live and not in `storage.json`, or listed and gone.

A table that holds rows is never retired by the count, however quiet it is. Client records leave only under a retention the owner set.

## Fixing a fault

1. One table at a time, with the code that uses it in the same piece of work.
2. Adding `created_at` to a table that has rows: add the column with no default, then set the default to `now()`. Old rows stay empty, because a made-up time is wrong data. Say `not null` only where the table is empty.
3. Adding `updated_at`: the same, with a `before update` trigger that sets it. Check first that no function inserts into the table without naming its columns, and that no history trigger copies its rows by position.
4. Never rename a column or table that live code uses just to match a name. Add the new one, move the code, land it, then remove the old one in a later piece of work.
5. A type change that rewrites a table over 100,000 rows runs outside the hours the app is used.
6. Read the change back from the database, and load the page that uses the table. The next night's count closes the ticket, never the one who made the fix.
