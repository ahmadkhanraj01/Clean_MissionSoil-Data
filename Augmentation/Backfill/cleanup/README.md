# Backfill/cleanup/ — messy-metadata scan, cleanup & apply

> **In Clean_MissionSoil-Data:** copied from `SoilWise_metadata_backfill/scripts/cleanup/` (commit `450a342`). Run from the repo root as `python Augmentation/Backfill/cleanup/<script>.py`. Wherever this file says `scripts/cleanup/`, read `Augmentation/Backfill/cleanup/`. The DB settings come from the repo-root `.env` (via `common/db.py`, `search_path = validate`), not `crosscheck/.env`, so the *schema* known issue below is fixed. The table of inputs, outputs and DB operations for every script is in [`../README.md`](../README.md).

Tooling behind `docs/cleanup/messy_data_report.md` and `docs/cleanup/messy_data_cleanup_report.md`:
find malformed free text in the SoilWise `records` table, produce a reviewable
before/after diff of the cleanup, and (once signed off) apply it.

> **Layout:** these scripts used to sit in a flat `scripts/` folder. Empty-abstract backfill is now in
> [`../abstracts/`](../abstracts/README.md), one-off inspectors in [`../diagnostics/`](../diagnostics/README.md),
> `records.url` / `distributions` work in [`../url/`](../url/README.md). Overview: [`../README.md`](../README.md).
> **Schema:** the scripts connect through `common.db` with `search_path = DB_SCHEMA` (default `validate`), so the
> unqualified `records` in their SQL is `validate.records`. The `--env` option is ignored.

> **Safety:** `find_messy.py`, `dry_run.py`, `analyse_diff.py` and `verify_diff.py`
> are **read-only** (they only `SELECT`). `apply_cleanup.py` is the only writer: it
> refuses to run without `--apply`, checks the live DB against the CSV first, takes
> a before-image backup, asserts row counts, and rolls back on mismatch.

---

## Status (2026-09-30, v4 run — done, verified)

| | v1 (scratchpad) | v2 | v3 (+pipe rule) | **v4 (+emoji rule)** |
| :--- | ---: | ---: | ---: | ---: |
| records scanned | 25,130 | 25,130 | 25,130 | 25,130 |
| records changed (dry run) | 6,412 | 6,532 | 6,533 | **6,538** |
| field-level change rows | 7,246 | 9,083 | 9,085 | **9,090** |
| residual HTML tags after cleaning | 38 | 0 | 0 | **0** |
| top-level `title`/`abstract` cleaned | ❌ never | ✅ | ✅ | ✅ |
| `target` per row | ❌ | ✅ | ✅ | ✅ `both` 2,503 / `column` 1,956 / `raw_metadata` 4,631 |
| `verify_diff.py` | n/a | PASS | PASS | **PASS** |

Artifacts of the original run (not copied into this repo; re-create them with the quick start), all under `output/`:
`output/scan/messy_records_v2.csv`, `output/dryrun/messy_cleanup_v4_{dryrun,before_after,changes,summary}.csv`,
`output/logs/v4_run.log`; apply-time files in `output/apply/*_backup.jsonl` and
`output/logs/apply_v4.log` (see `../docs/cleanup/messy_cleanup_applied_report.md`).

All 9,090 changes are classified: html_tag 3,702 · multi_space 3,254 ·
entity_decoded 1,286 · nfc 465 · whitespace_only 157 · placeholder_drop 112 ·
mojibake 60 · stray_quote 21 · emoji_removed 11 · bom_removed 10 · linebreak 10 ·
pipe_strip 2 · **unexplained 0**. (Primary label only; rows can carry several.)

What v3 and v4 added over v2:

* **Edge pipes (v3):** +2 rows / +1 record — `Name||` in `contact_persons` and
  `view_contacts` of one record. Whole-value `"|"` placeholders were already
  dropped in v2, so the rule changes little on the current DB.
* **Emoji (v4):** 15 rows / 10 records (14 abstract, 1 title) lose emoji. The
  report's 75 was an over-broad count (its regex also matched arrows/geometric
  shapes); real pictographs are few. Characters removed: ✔ ×25, 🧠 ×6, 🔹 ×5,
  🤖 ×3, and singles/pairs of 📎 📘 📂 🗺 ✅ ⚠ 👇 📽 🌾 🎥 📍 🔗. ✔/✅/⚠ are dingbats
  rather than emoji proper — review those rows if the symbols carry meaning.

Reconciliation with v1 (unchanged): 7,132 v2 rows touch `raw_metadata`, plus the
114 rows v1 would have used to fabricate new jsonb keys = 7,246 = v1's total.

---

## Files

### Core

| File | What it does | Writes |
| :--- | :--- | :--- |
| `cleanup_rules.py` | Shared regexes + cleaning functions. Imported by the scan, the dry run and the verifier so **detected == fixable** (v1 had two diverging copies of the tag regex). No DB or file I/O. | — |
| `clean_html_text.py` | Focused HTML-only pass: strips HTML/XML tags and decodes entities in `title` / `abstract` (column + `raw_metadata` copies), with no emoji/pipe/mojibake rules. Emits the same before/after CSV; `--apply` calls `apply_cleanup.py`. | `<prefix>_before_after.csv`; with `--apply`, DB |
| `find_messy.py` | Scan: flags records containing emoji, pipes, backslashes, control chars, mojibake, HTML tags, URL-encoding or irregular spacing. | `output/scan/messy_records.csv` (path via `--out`) |
| `dry_run.py` | Dry run: applies the rules and emits diffs, **never** an UPDATE. | `<prefix>_dryrun.csv`, `<prefix>_before_after.csv` |
| `analyse_diff.py` | Classify every change (html_tag / multi_space / entity_decoded / nfc / placeholder_drop / mojibake / stray_quote / bom_removed / linebreak / pipe_strip / emoji_removed / whitespace_only) and emit a review-friendly CSV. | `<prefix>_changes.csv`, `<prefix>_summary.csv` |
| `verify_diff.py` | Gate: residual tags/mojibake/spacing, invalid targets, token-level content loss (both sides use the same cleaner, so `CO<sub>2</sub>` → `CO2` on both). Exit 1 = needs review. | console only |
| `apply_cleanup.py` | **The only writer** for the cleanup pass: applies a signed-off `*_before_after.csv`: staleness check against the live DB, before-image backup, per-target `UPDATE`/`jsonb_set`, row-count assertion, rollback on mismatch; `--restore` writes a backup back. | `output/apply/*_backup.jsonl`, DB |


---

## Quick start

```bash
cd <repo root>   # any directory works; paths below are from the repo root

# 1. flag records (read-only)
python3 Augmentation/Backfill/cleanup/find_messy.py --out output/scan/messy_records_v3.csv

# 2. produce the diff (read-only; add --limit 500 for a smoke test)
python3 Augmentation/Backfill/cleanup/dry_run.py --out-prefix output/dryrun/messy_cleanup_v5

# 3. classify every change + build the review CSV (before/after per field)
python3 Augmentation/Backfill/cleanup/analyse_diff.py output/dryrun/messy_cleanup_v5_before_after.csv

# 4. gate before reviewing/applying
python3 Augmentation/Backfill/cleanup/verify_diff.py output/dryrun/messy_cleanup_v5_before_after.csv

# 5. apply (checks + backup + counts; only writes with --apply)
python3 Augmentation/Backfill/cleanup/apply_cleanup.py output/dryrun/messy_cleanup_v5_before_after.csv
python3 Augmentation/Backfill/cleanup/apply_cleanup.py output/dryrun/messy_cleanup_v5_before_after.csv --apply

```

DB credentials come from `<repo>/.env` via `common/db.py` (`DB_*`, `DB_*1` or `POSTGRES_*` names).
Dependencies: `psycopg2`, `python-dotenv`, `ftfy` (6.x).

### Just the HTML tags in title / abstract

If the only problem is markup such as `<b>`, `<sub>`, `<jats:p>`, `<scp>`, `<jats:styled-content>`, use the focused pass instead of the full v4 cleanup. In the pipeline it runs as **step 36** (backfill; sub-step 34b until 2026-12-18), right after step 35, and it is added automatically whenever step 35 is selected (`--no-36` skips it); like 34 it only writes the review CSV:

```bash
# pipeline: read-only pass, writes the review CSV
python Pipeline/run_pipeline.py --run --only 35      # 36 runs with it; add --no-36 to skip
python Pipeline/run_pipeline.py --run --only 36 --limit 500

# or run the script directly
# read-only scan -> reviewable before/after CSV
python3 Augmentation/Backfill/cleanup/clean_html_text.py
python3 Augmentation/Backfill/cleanup/verify_diff.py \
    Augmentation/Backfill/output/dryrun/html_cleanup_before_after.csv

# apply (runs verify_diff, then the usual backup/transaction/audit path)
python3 Augmentation/Backfill/cleanup/clean_html_text.py --apply --force
```

`--limit N` smoke-tests N records; `--columns-only` leaves the `raw_metadata` copies alone; `--out-prefix` changes the output name. Unlike `dry_run.py`, it does **not** remove emoji, pipes, control characters or fix general mojibake; it only decodes entities (including entity-encoded mojibake such as `&acirc;&euro;&ldquo;` → `–`) and normalises spacing. JATS labels (`<jats:title>Abstract</jats:title>`) are dropped, and `<sub>`/`<sup>` are joined to their word (`CO<sub>2</sub>` → `CO2`, not `CO 2`).

### Outputs

| File (defaults land in `output/scan/` and `output/dryrun/`) | Grain |
| :--- | :--- |
| `<prefix>_dryrun.csv` | one row per changed record: `id, identifier, changes` (JSON list of `{target, field, before, after}`) |
| `<prefix>_before_after.csv` | one row per change: `id, identifier, target, field, before, after` — **the sign-off artifact** |
| `<prefix>_changes.csv` | the same rows **plus `change_types` + `primary`** — the before/after-per-field CSV to review in a spreadsheet |
| `<prefix>_summary.csv` | aggregated: `field, target, change_type, rows, records` |

`target` says where the cleaned value belongs:

| target | meaning |
| :--- | :--- |
| `both` | the column and `raw_metadata` hold the *identical* value → one row covers both writes |
| `column` | top-level `records.title` / `records.abstract` only |
| `raw_metadata` | an existing jsonb key only |

---

## What is cleaned, and what is deliberately left alone

**Cleaned** (in this order, only where a value genuinely changes):

1. HTML/XML tags in `title`, `abstract`, `subjects` → replaced with a space (so
   `AbstractUndisturbed` → `Abstract Undisturbed`), **stripped twice** — see fix #1.
   `<sub>`/`<sup>` are the exception: their tags are dropped without a space
   (`CO<sub>2</sub>` → `CO2`), exactly as in `clean_html_text.py`, so the verifier
   does not count the joined token as lost text.
2. Stray backslash-quotes (`\"`) in plain text.
3. Mojibake via `ftfy` (quote-curling/width/ligature fixes disabled so only real
   encoding corruption is touched), with a gated CP1252 fallback for rare cases.
   Side effects that come with it and are intended: HTML-entity decoding
   (`&amp;`→`&`, `&ndash;`→`–`) and NFC normalization (`Miličić`).
4. Literal `"|"` / `""` placeholder entries dropped from
   `persons / organizations / contact_persons / contact_organizations / matched_subjects`
   and `"person"`/`"organization"` cleared inside `view_authors` / `view_contacts`.
5. Multi-space collapsed to a single space.
6. **Emoji removed** (`strip_emoji`, all cleaned fields, applied first): emoji,
   pictographs, dingbats and flags plus a trailing variation selector/ZWJ are
   deleted; the spacing left behind is collapsed by step 5. (v4)
7. **Edge pipes stripped** from `persons / organizations / contact_persons /
   contact_organizations / matched_subjects` items and from `person` /
   `organization` inside `view_authors` / `view_contacts`
   (`Name||` → `Name`, `|Name||` → `Name`); an item that is nothing but pipes is
   dropped. Inner pipes (`A | B`) are kept. (v3)

**Not cleaned:** pipes inside `subjects`/`title`/`abstract` body text (intentional
separators, e.g. `"PREPSOIL Interview | Niels Halberg"`), LaTeX/R/markdown
backslashes in abstracts, `%xx` inside real URLs, and the two one-off corruption
cases (the `S\xF6derstr\xF6m` name and the stray `\x7f` characters) — those need
a human call. Fields scanned but out of scope: `license`, `soilmission`,
`projects`, `project_acronyms`, `sources`.

---

## Fixes vs. the v1 scratchpad scripts

The v1 scripts lived in a `/tmp` scratchpad that has since been wiped; they are
superseded by this folder. Full write-up: `../docs/cleanup/cleanup_scripts_review.md`.

1. **Tags no longer come back.** v1 stripped tags, *then* ran ftfy — ftfy's
   `unescape_html="auto"` only protects entities when a literal `<` is present, so
   `<jats:p>&amp;lt;p&amp;gt;` decoded into a fresh `<p>` (9 titles + 29 abstracts
   still tagged). Now tags are stripped again after ftfy.
2. **Top-level columns are cleaned too.** v1 only ever built a new `raw_metadata`,
   so ~3,436 dirty values in `records.title` / `records.abstract` would have been
   left behind. Each copy is now cleaned **independently** — they are never synced,
   because ~7k abstracts differ (backfilled abstracts exist only in the column).
3. **The diff says where each change goes.** v1 had no `target` column and would
   have silently *created* 114 new jsonb keys. Keys are never created now; every
   row carries `target = both | column | raw_metadata`.
4. **Scanner and cleaner share one set of patterns** (`cleanup_rules.py`); the emoji
   regex no longer flags plain arrows/geometric symbols; the multi-space pattern
   matches on tab+space too.
5. **`clean_json_list` guards against non-object JSON**, and dropping an empty-string
   placeholder now counts as a change instead of being silently discarded.
6. **Sub/superscripts are joined in the full pass too.** `strip_html` used to
   replace every tag with a space, so step 35 emitted `N 2 O` / `CO 2` while
   `verify_diff` compared with `clean_html_only` (`N2O` / `CO2`). That made step 38 (then 36)
   report 928 rows of false "text loss". Both paths now use the same sentinel
   logic, and a regression test covers `clean_plain_text`.

---

## Applying (done for v4)

`apply_cleanup.py` implements the checklist: staleness check against the live DB,
fresh before-image backup (`output/apply/<prefix>_backup.jsonl`), one transaction
with per-target `SET title/abstract = %s` / `jsonb_set(...)`, row-count assertion
against the CSV (`--expect-records` / `--expect-rows`), `COMMIT` only on match, and
`--restore BACKUP.jsonl --apply` to undo. The v4 pass was applied on 2026-10-01 —
status and rollback instructions: `../docs/cleanup/messy_cleanup_applied_report.md`.
Post-apply re-scan: `output/scan/messy_records_postapply.csv` (original run).
