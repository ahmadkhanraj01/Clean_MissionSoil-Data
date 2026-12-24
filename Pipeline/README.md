# Pipeline

Tools to run and check the whole pipeline. Neither tool contains pipeline logic itself; they call the scripts in the other folders.

---

## `run_pipeline.py`

**Purpose:** runs the pipeline steps in order (see `../pipeline_dfd.html`), each as its own subprocess. Steps are numbered 1–47 in run order, without gaps or sub-steps. Renumbered twice on 2026-12-18: first the old sub-step 34b became 35 and land cover / land use was added (then step 44), then the DOI completer was added as step 9, which moved every later step up by one (harmonize 10–12, …, land cover / land use 45, migration 46–47).

| Mode | Command | What happens |
|---|---|---|
| List | `python Pipeline/run_pipeline.py` | prints the steps and each one's dry-run flag; runs nothing |
| Dry run | `python Pipeline/run_pipeline.py --run` | runs every step with its dry-run flag. Steps **without** a dry run (1, 2, 4, 5, 6, 17, 27, 28, 31) are skipped and reported as skipped |
| One stage / step | `--stage clean` · `--stage soilvoc` · `--only 13 14` · `--only 36` | filter. `--only 35` also runs 36 (the HTML-only pass); add `--no-36` to skip it |
| Live | `--run --live` | real run; you must type the database name to confirm |
| Live, unattended | `--run --live --confirm-db NAME` | same, but the name is an argument; it must equal the database in `.env`. The weekly cron job uses this (`../deploy/README.md`) |
| Part of the run | `--from-step 17` · `--to-step 45` | a range; `--from-step` resumes a stopped run |
| Keep going | `--keep-going` | do not stop at the first failed step |

| Direction | Target | Details |
|---|---|---|
| Input | `.env` | via `common.db` (shows which DB will be used) |
| Output | `Pipeline/logs/run_<timestamp>_<dry|live>.log` | full output of every step |
| Output | `Pipeline/logs/report_<timestamp>_<dry|live>.md` | status per step, failures with reason, warnings, resume command |
| Output | `Pipeline/logs/steps_<timestamp>_<dry|live>/` | `stepNN_<script>.log` per step, and `stepNN_<script>.ERROR.txt` for a failed one |
| Output | `Pipeline/logs/LAST_FAILURE.txt` | copy of the newest error file |
| DB | none directly | each step does its own reads and writes (see the folder READMEs) |

Dry-run flag per step: `--dry-run` for steps 3, 7, 8, 10, 11, 12 and 16. Steps 13, 14, 21 and 22 are dry by default (`--commit` / `--execute` when live). Step 15 (duplicate finder) only reads the DB and writes `data/detected_duplicates_for_review.json` for step 16. Steps 18 to 20 only read and write local files. Step 36 always writes `output/dryrun/html_cleanup_before_after.csv` and never updates the DB. Step 9 (DOI completer) is dry by default (`--commit` when live); its dry run reads the DB, asks Crossref / DataCite / OpenAIRE and saves `data/doi_completer_cache.json`, so the live run afterwards needs no new lookups. Step 45 (land cover / land use) is dry by default (`--commit` when live); its dry run only SELECTs and calls no API. SoilVoc steps 23–26, 29, 30 and 32 only read the DB and write files under `Augmentation/SoilVoc/`, so their run is the same in dry and live mode. `make_review_sheet.py` is left out on purpose (it would overwrite filled-in verdicts).

Backfill: steps 39, 41 and 42 get `--apply` in a live run, and their dry run only reads. Step 36 (`clean_html_text.py`, the focused HTML-only title/abstract pass) writes `output/dryrun/html_cleanup_before_after.csv` in both modes; applying it stays manual. Step 38 (`verify_diff`) exits 1 when the cleanup diff needs a person to review it, which stops the run unless you pass `--keep-going`. `cleanup/apply_cleanup.py`, the HTTP URL checks and the one-off source-URL pass are not in the runner; see `Augmentation/Backfill/README.md`.

| Stage | Steps |
|---|---|
| harvest | 1–7 |
| augment | 8–9 |
| harmonize | 10–12 |
| clean | 13–16 |
| types | 17–22 |
| soilvoc | 23–32 |
| backfill | 33–43 |
| spatial | 44 |
| landclass | 45 |
| migrate | 46–47 |

> `--only` runs just the steps named. The stages build on each other: re-harmonizing an already cleaned database (steps 10–12 alone) overwrites title, abstract, resource_type, language, license, url, spatial, dates and raw_metadata of every record with the raw harvest values, undoing steps 13–43, and brings back records the dedup (16) removed. After `--only 10 11 12`, run the later stages again. Step 9's results can reach an already cleaned `validate` without that, through `Augmentation/Enrichment/fill_validate_from_doi_completer.py` (not in the runner).

> Most `--dry-run` modes write inside a transaction and roll back. To check without any write at all, use `MSP_READ_ONLY=1` (below): such steps then stop at their first INSERT.

---

`parse_progress(line)` in `run_pipeline.py` reads `Progress: N/M`, `[n/m]` and tqdm lines (tested in `tests/unit/test_runner_safety.py`). Steps 27 and 28 need `MSP_ALLOW_NON_STAGE=1` on any database other than `msp-kh-stage` (the local `.env` sets it for `mydb`).

`--timeout` is the default for every step (1800 s). Steps 2, 3 and 4 (about 430, 450 and 900 projects, one page at a time; 2 h each), 5 (up to 1,500 new EU-FarmBook contributions; 6 h), 6 (full EU CAP crawl), 8 (abstract enrichment), 9 (DOI completer; with an empty cache about 25 min of DOI lookups and 35 min for the data.europa.eu datasets, one request each) and 45 (Mistral classification, about 0.43 records/s) use longer built-in defaults (steps 6, 8, 9 and 45: 2 h, 4 h, 2 h and 24 h) unless you pass an explicit different `--timeout`. A live step 6 crawls 8 project pages at once and stops discovery when listing pages bring no new project; step 8 looks DOIs up in lists (Crossref 100, OpenAlex 50 per request) and skips DOIs cached as "no abstract anywhere" (`data/enrich_abstracts_cache.json`, rechecked after 30 days). Step 9 asks Crossref (100 DOIs per request), then DataCite (100) and OpenAIRE (10, its limit) only for fields still missing, and skips DOIs answered in the last 30 days (`data/doi_completer_cache.json`).

---

**Dry runs are read-only by default.** For a dry run the runner sets `MSP_READ_ONLY=1`, so PostgreSQL refuses every write, whatever a script does. Steps that try a write then show `OK (read-only)`. `--no-read-only` gives the old behaviour (a dry run may write inside its own transaction and roll back). A live run is never read-only.

**`--limit` never overwrites the full output.** Steps 20, 35, 36 and 40 write to a `_limit_run` folder instead (`data/_limit_run/`, `Augmentation/Backfill/output/dryrun/_limit_run/`, `Augmentation/Backfill/output/url/_limit_run/`). Step 8 writes only its miss cache (`data/enrich_abstracts_cache.json`), which a `--limit` run adds to but never empties. Steps that read those files (20, 21, 36, 37, 40) keep reading the last full run. In step 9, `--limit N` caps the items looked up. In step 45, `--limit N` caps the records sent to Mistral: `--run --live --only 45 --limit 50` is a cheap trial.

---

## `failure_log.py`

**Purpose:** explains a failed step; used by the runner. The reason is the exception of the last traceback, else the last error line, else the last output line; timeouts and killed processes (out of memory) are named. `EARLIER` in the error file is the first error printed before that, often the real cause. The database host, passwords and API keys are masked in all logs.

| Status | Meaning | Stops the run |
|---|---|---|
| `OK` | exit code 0 | no |
| `OK (n warnings)` | exit code 0, but the script reported errors for single items; the report lists them | no |
| `OK (read-only)` | a read-only session blocked the first write | no |
| `FAILED (exit n)`, `FAILED (SIGKILL)`, `TIMEOUT` | see the error file | yes, unless `--keep-going` |
| `INTERRUPTED` | Ctrl+C, `kill` or server shutdown | yes |
| `NOT RUN` | an earlier step stopped the run | |

A step that lost data must exit with a non-zero code: Solr answering an error twice (7), a harmonize batch that failed (11), an incomplete catalogue download (17, the old file is kept) and a harvester that stored nothing (1, 2, 4, 5).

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
