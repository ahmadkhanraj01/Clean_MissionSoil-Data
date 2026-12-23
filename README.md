# Clean_MissionSoil-Data

The cleaned MissionSoil data pipeline. It harvests soil-knowledge records into PostgreSQL and moves them through three layers:

```
external sources ──► harvest.* (raw payloads) ──► validate.* (relational, cleaned, linked) ──► metadata.* (published)
```

**📊 Pipeline data-flow diagram (DFD): [open the interactive page](https://claude.ai/artifact/Mjc7awFNtsZ8fHSTqD4MUH)**: all 47 numbered steps, with the tables and files each script reads and writes, and a zoomable overview. The same page is in this repo as [`pipeline_dfd.html`](pipeline_dfd.html); download it and open it in a browser.

It combines three sources:

| From | What | Folders here |
|---|---|---|
| `MissionSoil-Data`, branch `mahnoor` | harvesters, harmonizers, cleaning, resource types, migration | `Harvesting/`, `Harmonize/`, `Augmentation/{Enrichment,Cleanning-Scripts,Resource_Types}/`, `Migration/` |
| `soil-vocabs/tasks` | SoilVoc concepts and record links, noise keywords (tasks 01, 03–07; the LLM task 02 was not copied) | `Augmentation/SoilVoc/` |
| `github.com/ahmadkhanraj01/SoilWise_metadata_backfill` | text cleanup, empty abstracts, `records.url`, `distributions` (without `crosscheck/`) | `Augmentation/Backfill/` |
| `K2X/landcover-landuse-classifier` | land cover / land use classifier (Mistral), label hints (without the Streamlit UI) | `Augmentation/LandClass/` |

The originals were only read. Everything here is a copy; the changes are listed in `CLEANUP_PLAN.md`.

| Document | What |
|---|---|
| `README.md` | this file: setup, how to run, folders |
| `CLEANUP_PLAN.md` | where every script came from, what was changed, problems found, status |
| `pipeline_dfd.html` | data-flow diagram: every step, the tables and files it reads and writes (zoomable overview). Published at https://claude.ai/artifact/Mjc7awFNtsZ8fHSTqD4MUH |
| `deploy/README.md` | running the pipeline on a server: CI/CD, weekly cron job, failure logs, common problems |
| `<folder>/README.md` | every folder: purpose of each script, input/output tables and files, read/write operations |

## Setup

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
playwright install chromium        # only for the EU-FarmBook harvesters
cp .env.template .env              # then fill in the DB settings
```

`requirements.txt` also lists `rdflib` (SoilVoc) and `ftfy` (Backfill text cleanup), and `geopandas` + `shapely` (Crossborder). `pg_dump` must be on the PATH for the migration.

**`.env`:** use the suffixed names from `.env.template`:
- `DB_HOST1 … DB_SCHEMA1` is the working database (stage, schema `validate`).
- `DB_*2` (dev) is optional and only used by `Augmentation/SoilVoc/03_stage_vs_dev`.
- `MISTRAL_API_KEY` is needed by step 45 to classify land cover / land use (record titles and abstracts are sent to Mistral).

`common/db.py` also accepts the unsuffixed `DB_*` and `POSTGRES_*` spellings. The SoilVoc scripts read `DB_*1` directly, so keep the suffix. Every script finds the repo-root `.env` itself, so it can run from any directory.

## Run

```bash
python Pipeline/run_pipeline.py                            # list the steps and their dry-run flags
python Pipeline/run_pipeline.py --run                      # dry run of every step that has one
python Pipeline/run_pipeline.py --run --stage backfill     # dry run of one stage
python Pipeline/run_pipeline.py --run --live --only 38     # real run of one step (asks you to type the DB name)
python Pipeline/run_pipeline.py --run --live --from-step 17   # continue a stopped live run at step 17
python Pipeline/verify_readonly.py                         # read-only check: tables/columns used by the scripts vs the DB
MSP_READ_ONLY=1 python <any script>                        # PostgreSQL rejects every write from that process
```

Each run writes its logs to `Pipeline/logs/`; when a step fails, `Pipeline/logs/LAST_FAILURE.txt` says why. `--keep-going` continues after a failed step, `--from-step N` resumes.

**On a server:** `deploy/run_weekly.sh` runs steps 1–45 every Sunday from cron, on code that passed all tests. Publishing (46–47) stays manual. Setup, settings, reading a failure and publishing: [`deploy/README.md`](deploy/README.md). Installed on the server, cron not switched on yet.

| Stage | Steps | Folder | Reads → writes |
|---|---|---|---|
| setup | 0 | `Migration/validate_schema.sql` | creates `validate.*` (empty database only) |
| harvest | 1–7 | `Harvesting/*` | ESDAC, EU-FarmBook, EU CAP, CORDIS, SoilWise Solr → `harvest.projects`, `harvest.items` |
| augment | 8–9 | `Augmentation/Enrichment` | Crossref / DataCite / OpenAlex → missing abstracts (8); Crossref / DataCite / OpenAIRE → missing date and authors of DOI items, OpenAIRE Graph and data.europa.eu for items without a DOI (9, the DOI completer), all in `harvest.items` |
| harmonize | 10–12 | `Harmonize/` | `harvest.*` → `validate.*`; source names are made consistent through `common/sources.py` |
| clean | 13–16 | `Augmentation/Cleanning-Scripts` | subjects, languages, find duplicates (15), merge them (16) |
| types | 17–22 | `Augmentation/Resource_Types` | OGC API + DOI registries → `validate.records.resource_type` |
| soilvoc | 23–32 | `Augmentation/SoilVoc` | SoilVoc.ttl + subjects → `validate.soilvoc`, `validate.record_soilvoc`, noise marks |
| backfill | 33–43 | `Augmentation/Backfill` | text cleanup, abstracts ← title, `records.url`, `distributions`; step 36 is the HTML-only title/abstract pass |
| spatial | 44 | `Augmentation/Crossborder` | `records.spatial` bounding box → countries covered → `validate.record_crossborder` |
| landclass | 45 | `Augmentation/LandClass` | labels from `metadata` (by identifier), the score cache, then Mistral → `validate.record_landcover`, `validate.record_landuse` and the two type lists |
| migrate | 46–47 | `Migration/` | `validate.*` → `metadata.*`; step 47 relinks `recommendation_events` (and any land rows step 45 did not fill) to the new record ids |

> **Rerunning one stage:** the stages build on each other. In particular, re-harmonizing an already cleaned database (steps 10–12 alone) overwrites title, abstract, resource_type, language, license, url, spatial, dates and raw_metadata of every record with the raw harvest values, undoing steps 13–43, and brings back records the dedup (16) removed. Run the later stages after it, or, for step 9's dates and authors, use `Augmentation/Enrichment/fill_validate_from_doi_completer.py` instead (done on dev 2026-12-18).

### What a dry run does

- **Skipped (no dry run):** steps 1, 2, 4, 5, 6, 17, 27, 28 and 31. Run them on purpose with `--live --only N`.
- **Write, then roll back:** most other steps. They stop at the first write when `MSP_READ_ONLY=1` is set.
- **Read only, write files:** SoilVoc 23–26, 29, 30, 32 and Backfill 33–38, 40, 43, and step 15 (duplicate finder).
- **Read only, asks public APIs:** step 9 (DOI completer) looks the DOIs and ids up and saves its cache file, so the live run afterwards only writes.
- **Read only, no API call:** step 45 (land cover / land use) prints what it would carry over, take from its cache and send to Mistral, with a cost estimate.
- **Manual on purpose, not in the runner:**
  - `Backfill/cleanup/apply_cleanup.py` needs a person to sign off the diff. Step 36 only writes `output/dryrun/html_cleanup_before_after.csv` (it runs automatically with step 35); applying it uses this same manual step.
  - `SoilVoc/07…/make_review_sheet.py` would overwrite verdicts people filled in.
  - The HTTP URL checks take hours.

## Folders

| Folder | Purpose |
|---|---|
| `common/` | `db.py` (`.env`, connections, read-only switch), `record_keys.py` (match records across a rebuild by identifier), `database.py` (harvester DB helpers), `utils.py` (DOI/PID), `text_cleaning.py` (keyword cleaner), `sources.py` + `source_aliases.json` (one name per source), `config.py`, `keyword_matching.py` |
| `Harvesting/Projects_Registry/` | ESDAC + Mission Soil Platform projects → `harvest.projects` |
| `Harvesting/CORDIS/` | CORDIS SPARQL project metadata → `harvest.items` |
| `Harvesting/EUFarmbook/` | EU-FarmBook projects → `harvest.projects`, contributions → `harvest.items` |
| `Harvesting/EUCAP/` | EU CAP projects → `harvest.projects` + `harvest.items`; practice abstracts → JSON |
| `Harvesting/Solar_API/` | SoilWise Solr API → `harvest.items` (schema.org) |
| `Augmentation/Enrichment/` | missing abstracts from Crossref / DataCite / OpenAlex (step 8); the DOI completer: date and authors from Crossref / DataCite / OpenAIRE, and for OpenAIRE ids and data.europa.eu datasets without a DOI (step 9); `fill_validate_from_doi_completer.py` (one-off) copies step 9's results into an already cleaned `validate` |
| `Harmonize/` | `harvest.*` → `validate.*` |
| `Augmentation/Cleanning-Scripts/` | subjects, languages and duplicate records in `validate.*` |
| `Augmentation/Resource_Types/` | `validate.records.resource_type` from the OGC API and DOI registries |
| `Augmentation/SoilVoc/` | SoilVoc → `validate.soilvoc`, `validate.record_soilvoc`, noise subjects; plus analyses (tasks 01, 03, 05), `curation/`, `vocab/` |
| `Augmentation/Backfill/` | messy-text cleanup, empty abstracts ← title, `records.url`, missing `distributions`, URL checks, diagnostics |
| `Augmentation/Crossborder/` | how many of 45 European countries each `records.spatial` box covers → `validate.record_crossborder` |
| `Augmentation/LandClass/` | land cover (LUCAS A–H) and land use (U1–U4) per record → `validate.record_landcover`, `validate.record_landuse` |
| `Migration/` | `validate_schema.sql`, `validate.*` → `metadata.*` |
| `Pipeline/` | `run_pipeline.py`, `failure_log.py` (why a step failed), `verify_readonly.py`, `logs/` |
| `deploy/` | the weekly cron job on a server: `run_weekly.sh`, `preflight.py`, `crontab.example` |
| `_archive/` | one-off and legacy scripts, kept for reference only (they will not run as-is) |
| `data/` | local input/output files (git-ignored) |

## Tests

`python -m pytest` (needs `pip install -r requirements-dev.txt`) runs about 380 checks in about 100 seconds: static, unit, and a database part that starts its own throwaway PostgreSQL (never stage or dev). See `tests/README.md`. CI runs them on every pull request and push (`.github/workflows/pr.yml`); a push to `main` that passes moves the branch `production`; `git pushall` waits for that before it pushes to CodeCommit, where the server gets its code.

## Open issues (checked read-only on msp-kh-stage)

| # | Issue | Where |
|---|---|---|
| 1 | ~~Migration dropped `metadata` and copied 16 tables~~ **Fixed 2026-11-20.** Step 46 (then numbered 43) now renames the old `metadata` to `metadata_backup_<ts>`, copies every `validate` table, and carries over `metadata`-only data (landcover, landuse, `recommendation_events`). Dry run by default, `--commit` to apply. Tested on a throwaway PostgreSQL, not yet on dev or stage | `Migration/migrate_validate_to_metadata.py` |
| 2 | The Solr harvester inserts `harvest.items.updated_date`, which does not exist on stage | `Harvesting/Solar_API/harvest_solr_records.py` |
| 3 | The CORDIS harvester needs `harvest.sources`, which does not exist on stage | `Harvesting/CORDIS/` |
| 4 | ~~The subject cleaner turns `'4 per 1000" initiative'` into `'per 1000" initiative'`~~ **Fixed 2026-12-03** (`common/text_cleaning.py`; test `test_sb1`) | `Augmentation/Cleanning-Scripts/clean_stage_subjects.py` |
| 5 | ~~No script produced `data/detected_duplicates_for_review.json`~~ **Fixed 2026-12-02:** step 15 (`detect_duplicates.py`) writes it. Still no script produces `data/language_recovered.csv` (optional input of step 14) | steps 14, 15 |
| 6 | ~~Rerunning `harmonize_all_to_validate.py` duplicates distributions~~ **Fixed 2026-12-10:** steps 10–12 skip links a record already has (`common/distributions.py`); `Augmentation/Cleanning-Scripts/dedupe_distributions.py` removed the existing copies on `mydb` (74,574 rows; run it once on stage/dev too). Still open: `--sync-distributions` empties `validate.distributions` | `Harmonize/` |
| 7 | ~~`verify_diff` reported 2 rows that may lose words~~ **Fixed 2026-12-02:** a deleted PDF-hyphen control character (`\x02`) was counted as lost words. Step 38 (then 36) now passes and lists the words that were joined (info) | Backfill step 38 |
| 8 | `build_url_column.py --apply` runs `ALTER TABLE`, which needs the owner of `validate.records` | Backfill step 41 |
| 9 | `record_soilvoc` rows are deleted together with their record, so rerun SoilVoc 25–32 after a dedup (step 16) | SoilVoc |
| 10 | ~~No step produced land cover / land use: `validate.record_landcover` and `record_landuse` were empty, and `metadata` only kept the 2026-10-14 classifier run (12,204 of 39,008 records on dev)~~ **Added 2026-12-18:** step 45. Still open: its first live run on dev (needs `MISTRAL_API_KEY`; a dry run estimates 19,001 records, about $8 and 12 h after seeding the cache from run 20261014-144936) | `Augmentation/LandClass/` |
