# Pipeline

Tools to run and check the whole pipeline. Neither tool contains pipeline logic itself; they call the scripts in the other folders.

---

## `run_pipeline.py`

**Purpose:** runs the pipeline steps in order (see `../pipeline_dfd.html`), each as its own subprocess. Steps are numbered 1–44 plus sub-step 34b.

| Mode | Command | What happens |
|---|---|---|
| List | `python Pipeline/run_pipeline.py` | prints the steps and each one's dry-run flag; runs nothing |
| Dry run | `python Pipeline/run_pipeline.py --run` | runs every step with its dry-run flag. Steps **without** a dry run (1, 2, 4, 5, 6, 16, 26, 27, 30) are skipped and reported as skipped |
| One stage / step | `--stage clean` · `--stage soilvoc` · `--only 12 13` · `--only 34b` | filter. `--only 34` also runs 34b; add `--no-34b` to skip it |
| Live | `--run --live` | real run; you must type the database name to confirm |
| Keep going | `--keep-going` | do not stop at the first failed step |

| Direction | Target | Details |
|---|---|---|
| Input | `.env` | via `common.db` (shows which DB will be used) |
| Output | `Pipeline/logs/run_<timestamp>_<dry|live>.log` | full output of every step |
| DB | none directly | each step does its own reads and writes (see the folder READMEs) |

Dry-run flag per step: `--dry-run` for steps 3, 7, 8, 9, 10, 11 and 15. Steps 12, 13, 20 and 21 are dry by default (`--commit` / `--execute` when live). Step 14 (duplicate finder) only reads the DB and writes `data/detected_duplicates_for_review.json` for step 15. Steps 17 to 19 only read and write local files. Sub-step 34b always writes `output/dryrun/html_cleanup_before_after.csv` and never updates the DB. SoilVoc steps 22–25, 28, 29 and 31 only read the DB and write files under `Augmentation/SoilVoc/`, so their run is the same in dry and live mode. `make_review_sheet.py` is left out on purpose (it would overwrite filled-in verdicts).

Backfill: steps 37, 39 and 40 get `--apply` in a live run, and their dry run only reads. Sub-step 34b (`clean_html_text.py`, the focused HTML-only title/abstract pass) writes `output/dryrun/html_cleanup_before_after.csv` in both modes; applying it stays manual. Step 36 (`verify_diff`) exits 1 when the cleanup diff needs a person to review it, which stops the run unless you pass `--keep-going`. `cleanup/apply_cleanup.py`, the HTTP URL checks and the one-off source-URL pass are not in the runner; see `Augmentation/Backfill/README.md`.

| Stage | Steps |
|---|---|
| harvest | 1–7 |
| augment | 8 |
| harmonize | 9–11 |
| clean | 12–15 |
| types | 16–21 |
| soilvoc | 22–31 |
| backfill | 32–41 |
| spatial | 42 |
| migrate | 43–44 |

> Most `--dry-run` modes write inside a transaction and roll back. To check without any write at all, use `MSP_READ_ONLY=1` (below): such steps then stop at their first INSERT.

---

`parse_progress(line)` in `run_pipeline.py` reads `Progress: N/M`, `[n/m]` and tqdm lines (tested in `tests/unit/test_runner_safety.py`). Steps 26 and 27 need `MSP_ALLOW_NON_STAGE=1` on any database other than `msp-kh-stage` (the local `.env` sets it for `mydb`).

`--timeout` is the default for every step (1800 s). Steps 6 (full EU CAP crawl) and 8 (DOI enrichment) use longer built-in defaults (2 h and 4 h) unless you pass an explicit different `--timeout`. A live step 6 crawls 8 project pages at once and stops discovery when listing pages bring no new project; step 8 looks DOIs up in lists (Crossref 100, OpenAlex 50 per request) and skips DOIs cached as "no abstract anywhere" (`data/enrich_abstracts_cache.json`, rechecked after 30 days).

---

**Dry runs are read-only by default.** For a dry run the runner sets `MSP_READ_ONLY=1`, so PostgreSQL refuses every write, whatever a script does. Steps that try a write then show `OK (read-only)`. `--no-read-only` gives the old behaviour (a dry run may write inside its own transaction and roll back). A live run is never read-only.

**`--limit` never overwrites the full output.** Steps 19, 34 and 38 write to a `_limit_run` folder instead (`data/_limit_run/`, `Augmentation/Backfill/output/dryrun/_limit_run/`, `Augmentation/Backfill/output/url/_limit_run/`). Step 8 writes only its miss cache (`data/enrich_abstracts_cache.json`), which a `--limit` run adds to but never empties. Steps that read those files (20, 21, 35, 36, 39) keep reading the last full run.

---

## `verify_readonly.py`

**Purpose:** a read-only health check comparing the code with the database in `.env`.
- Scans every script for `FROM / JOIN / INTO / UPDATE <schema>.<table>`, INSERT column lists and UPDATE … SET columns.
- Checks that each table and column exists, and shows row counts.
- Lists DB tables that no script references.

| Direction | Target | Operation |
|---|---|---|
| Input | all `*.py` under `Harvesting/`, `Augmentation/` (incl. `SoilVoc/`), `Harmonize/`, `Migration/` | read files |
| Input | `information_schema.columns`; `harvest`, `validate`, `metadata` tables | SELECT (column lists, `count(*)`) |
| Output | console report; exit code 1 if anything is missing | none |

It forces `MSP_READ_ONLY=1`, so the session has `default_transaction_read_only=on`, and it refuses to run if the session is not read-only.

```bash
python Pipeline/verify_readonly.py
```
Last result on `msp-kh-stage`: 1 problem (`harvest.items.updated_date` is used by `harvest_solr_records.py` but does not exist).

---

## Read-only mode for any script

```bash
MSP_READ_ONLY=1 python <any script>
```
`common/db.py` (and `Augmentation/SoilVoc/paths.py` for the SoilVoc scripts) then adds `-c default_transaction_read_only=on` to `PGOPTIONS`, and PostgreSQL rejects every INSERT / UPDATE / DELETE / DDL from that process.
