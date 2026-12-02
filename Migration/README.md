# Migration

Schema setup and the final copy from `validate` (staging) to `metadata` (published).

---

## `validate_schema.sql` (pipeline step 0)

**Purpose:** DDL for the `validate` schema, with primary/foreign keys and indexes. It creates 20 tables:
- `records`, `sources`, `subjects`, `persons`, `organizations`, `projects`, `distributions`, `attributes`
- `landcover_types`, `landuse_types`, `recommendation_events`, `alembic_version`
- the junctions `record_source`, `record_subject`, `record_person`, `record_organization`, `record_project`, `record_landcover`, `record_landuse`, `person_organization`

Run it once on an empty database.

| Direction | Target | Operation |
|---|---|---|
| Output | `validate.*` | CREATE SCHEMA / TABLE / INDEX / constraints |

```bash
psql "$(python -c 'import sys; sys.path.insert(0,"."); from common.db import db_url; print(db_url())')" -f Migration/validate_schema.sql
```
On `msp-kh-stage` the schema is managed by Alembic (`validate.alembic_version`) and also has `soilvoc` and `record_soilvoc`, which this file does **not** create. Check it against the live schema before using it.

---

## `migrate_validate_to_metadata.py` (pipeline step 41)

**Purpose:** publishes `validate` as `metadata`. Rewritten on 2026-11-20: the old version dropped `metadata` and copied a fixed list of 16 tables, which on stage/dev would have destroyed the tables that only `metadata` (or only the later pipeline steps) holds.

One transaction:
1. `pg_dump --schema-only` of `validate` (without `records_backup_*`) gives the DDL, rewritten for `metadata`. The dump's `SET` lines are removed, because a newer `pg_dump` writes settings an older server rejects (`transaction_timeout` on PostgreSQL 14).
2. The existing `metadata` is **not dropped**: it is renamed to `metadata_backup_<timestamp>` and stays as a full backup.
3. A new `metadata` is created from the DDL, and **every** table found in `validate` is copied in foreign-key order. Tables the later steps add (`soilvoc`, `record_soilvoc`, `record_crossborder`, ...) are included automatically.
4. A table that is **empty in `validate`** but had rows in the old `metadata` (landcover, landuse, `recommendation_events`, `alembic_version`, ...) is carried over from the backup. A nullable reference to a record that no longer exists is set to NULL; any other orphan row is skipped and counted.
5. It prints validate / old metadata / new metadata row counts per table and warns where the new table is smaller than the old one, or where a table exists only in the old `metadata`.

| Direction | Schema / table | Operation | Details |
|---|---|---|---|
| Input | `validate.*` | `pg_dump` (schema only), SELECT | **read only** |
| Backup | `metadata` → `metadata_backup_<ts>` | `ALTER SCHEMA … RENAME` | only when `metadata` already has tables |
| Output | `metadata.<table>` | CREATE (from DDL), INSERT … SELECT | every `validate` table |
| Output | `metadata.<table>` | INSERT … SELECT from the backup | only tables empty in `validate` |

**Dry run by default:** everything runs and is rolled back. `--commit` keeps it. With `MSP_READ_ONLY=1` it stops at the first write.

```bash
python Migration/migrate_validate_to_metadata.py            # dry run
python Migration/migrate_validate_to_metadata.py --commit   # apply
```
Needs `pg_dump` on the PATH and the right to rename/create schemas. `--source` / `--target` change the schema names.

**Tested on a throwaway PostgreSQL 14** with a small `validate` (including `soilvoc`, `record_soilvoc`, `record_crossborder`) and a legacy `metadata` with landcover and event rows. The dry run left no trace; `--commit` produced the new `metadata`, kept the old data in the backup schema, left `validate` unchanged, and kept all events (one with its record link set to NULL). **Not yet run on dev or stage.** Before the first real run, do a dry run there (it needs a user that may rename and create schemas) and read the comparison table.

Things to know on dev (2026-11-20): `metadata` there is an older dataset (33,566 records, against 38,211 in `validate`), and it holds `record_landcover` (14,842), `record_landuse` (14,419), the type tables and `recommendation_events` (1,004), all empty in `validate`. These are carried over, minus rows whose record is not in `validate`; the old schema stays in the backup.
