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

## `migrate_validate_to_metadata.py` (pipeline step 46)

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

**Record ids change on a rebuild.** Step 46 carries the metadata-only rows by record id, so after a rebuild (new ids) it drops every landcover/landuse row and sets `recommendation_events.record_id` to NULL. Step 47 (below) relinks them.

**Land cover / land use are no longer metadata-only (2026-12-18).** Step 45 (`Augmentation/LandClass/classify_land.py`) fills `validate.record_landcover`, `record_landuse` and both type lists before this step: it carries the `metadata` labels over by identifier and classifies the rest. Those tables are then not empty in `validate`, so this step copies them like any other table and does not carry the old rows over.

Things to know on dev (2026-11-20): `metadata` there is an older dataset (33,566 records, against 38,211 in `validate`), and it holds `record_landcover` (14,842), `record_landuse` (14,419), the type tables and `recommendation_events` (1,004), all empty in `validate`. These are carried over, minus rows whose record is not in `validate`; the old schema stays in the backup.

---

## `relink_metadata_links.py` (pipeline step 47)

**Purpose:** after step 46, links `record_landcover`, `record_landuse` and `recommendation_events` to the **new** record ids. A rebuild gives every record a new id; step 46 copies these metadata-only rows by id, so it drops them (land tables) or sets their `record_id` to NULL (events). First needed on dev on 2026-12-17: 0 of 14,842 landcover rows survived step 46 (then numbered 43). With step 45 in place, this step's land part only covers records step 45 left without a row.

One transaction, reading the newest `metadata_backup_*` schema (or `--backup`):
1. Old record id → identifier from the backup's `records`, then its `records_backup_*` snapshots (the first one found wins).
2. Old id → new id in `metadata.records`: the same id if it still exists; else the same identifier; else the same identifier after normalising (DOI URL prefix `https://doi.org/`, case, trailing `.,;`) **only if that hits exactly one** new record. About 60% of the dev matches needed the normalising: the harmonizer now stores DOIs without the URL prefix.
3. Land tables: inserts the backup rows whose new record has no row yet (one per record: the exact match first, then the newest `classified_at`). Existing rows are never changed.
4. `recommendation_events`: fills a NULL `record_id` from the backup row with the same event id, and adds backup events missing from `metadata`.
5. Prints per table what was linked and what could not be (`no match`: the record is gone from the rebuild; `ambiguous`: the key hits several new records).

| Direction | Schema / table | Operation | Details |
|---|---|---|---|
| Input | `metadata_backup_<ts>.records`, `records_backup_*` | SELECT | old id → identifier |
| Input | `metadata.records` | SELECT | new id ← identifier |
| Output | `metadata.record_landcover`, `metadata.record_landuse` | INSERT … ON CONFLICT DO NOTHING | rows not linked yet |
| Output | `metadata.recommendation_events` | UPDATE (NULL `record_id` only), INSERT missing events | |

**Dry run by default** (rolled back); `--commit` keeps it. A second run changes nothing. Without a backup schema it prints `nothing to relink` and exits 0. Tests: `tests/unit/test_relink.py` (RL1 to RL8), `tests/db/test_relink_step.py` (RL20 to RL25).

```bash
python Migration/relink_metadata_links.py            # dry run
python Migration/relink_metadata_links.py --commit   # apply
```
