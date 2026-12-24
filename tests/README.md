# Tests

Run from the repo root (`Clean_MissionSoil-Data/`):

```bash
pip install -r requirements-dev.txt
python -m pytest                 # everything except the nightly live checks
python -m pytest -m static       # Layer 1: repo checks (compile, step table, docs, secrets)
python -m pytest -m unit         # Layer 2: pure logic, no database, no network
python -m pytest -m db           # Layers 3 and 4: needs PostgreSQL binaries (initdb) or TEST_DATABASE_URL
python -m pytest -m nightly      # Layer 5: live APIs (skipped unless RUN_NIGHTLY=1)
python -m pytest --update-golden # rewrite tests/golden/ from the current seed run
```

The tests never read `.env` for a connection and never touch stage or dev. Database tests (marker `db`) use
a throwaway PostgreSQL only. Plan and test IDs: `TEST_PLAN.md` (private, git-ignored).

| File | Test IDs | Covers |
|---|---|---|
| `unit/test_static.py` | S1 to S10 | all `.py` compile; `STEPS` is 1..47 in order; scripts exist; stages known; `--limit` flags; imports; README stage ranges; `pipeline_dfd.html`; no secret in files; libraries import |
| `unit/test_detect_duplicates.py` | DD1 to DD13 | `doi_key`, rules R1 and R2, skipped types, winner choice, fill of empty columns, JSON keys read by step 16, the CLI entry point that writes both files |
| `unit/test_only_new.py` | NK1 to NK8 | `norm_key`, `filter_new` (hash known, DOI known in another case, empty identifier), `--only-new --dry-run` writes nothing |
| `unit/test_solr_mapping.py` | SM1 to SM5 | `map_doc_to_row` (identifier, source, project, schema JSON, both hash branches) and `load_known_keys` (normalise, empty rows, missing table rollback) |
| `unit/test_verify_diff.py` | VD1, VD2, VD3, VD8 | control characters are not lost text, joined words are listed, a real loss fails, empty CSV passes |
| `unit/test_runner_safety.py` | RP1, X3, X4, X11 to X16 | progress parser; `--live` with the wrong database name is cancelled; the right name is asked once; step 36 is added automatically with step 35 (and can be switched off with `--no-36`); step 45 sits between crossborder (44) and the migration (46), dry by default; step 9 (DOI completer) sits between the abstracts (8) and harmonizing (10), dry by default, takes `--limit` |
| `unit/test_failure_log.py` | FL1 to FL14 | why a step failed (traceback, error line, timeout, signal), masked secrets, error files, warnings, `NOT RUN`, resume command, `--confirm-db`, `--from-step` / `--to-step`, a timeout also kills child processes |
| `unit/test_push_all.py` | PA1 to PA3 | `deploy/push_all.sh` (`git pushall`): only commits whose tests passed reach CodeCommit, and only the branch `Ahmad` |
| `unit/test_run_weekly.py` | CW1 to CW10, PF1 to PF3 | `deploy/run_weekly.sh` with a temporary git remote and a stub runner: update, ignored files kept, resume without update, lock, never discards work on a branch, old logs deleted; `deploy/preflight.py` names each missing setting |
| `unit/test_soilwise_fetch.py` | HF1, HF2, OG1 to OG5 | step 17 saves the whole catalogue, also records without a type; it retries a page, and keeps the old file and exits 1 when a download is incomplete |
| `db/test_hidden_failures.py` | HF10 to HF14 | Solr error, failed harmonize batch and DB helper errors give a non-zero exit; one bad CORDIS record does not lose the others |
| `unit/test_harvest_complete.py` | HC1 to HC21 | steps 2, 3, 5 and 12 read whole lists: HTTP 500 in the middle, all pages, limit and continue, no error page stored, broken EU CAP search, project names and existing rows, abstracts linked by project page |
| `db/test_harvest_projects.py` | HP1 to HP4 | ESDAC closed or timing out does not lose Mission Soil; step 3 keeps rows of other sources; step 4 asks each real grant once; step 5 knows what is stored |
| `unit/test_relink.py` | RL1 to RL8 | step 47 matching (`common/record_keys.py`): DOI URL / case / trailing punctuation normalising, exact before normalized, ambiguous and missing keys are not linked, an id that still exists keeps itself, the first identifier of a repeated old id wins |
| `unit/test_stage_guard.py` | X5, X6 | steps 27, 28 and 31 refuse any database except `msp-kh-stage` before connecting |
| `unit/test_landclass.py` | LC1 to LC9b | step 45: labels from scores (level thresholds, parent rule, deepest codes, order, repeated codes), cache key, the fingerprints of run 20261014-144936 are kept, 99/52 classes parents first, score cache append/reload, Mistral cascade with a fake `requests.post` (land use gate, single-child pass-down), no key refuses to start |
| `unit/test_doi_completer.py` | DC1 to DC18 | step 9: DOI from the identifier or exactly one doi.org link, which fields are missing (date, authors; never the publisher alone), projects left out, Crossref / DataCite / OpenAIRE reply shapes to date and persons (no consortia or organisations as authors, no repeats), only date and authors added as schema.org (no publisher), cache freshness, a DOI shared by two OpenAIRE results is not used, a failed request marks its batch, batch sizes within the API limits (OpenAIRE 10), future and Buddhist-calendar dates dropped; DC14–DC18: the OpenAIRE id or data.europa.eu dataset URI as key when there is no DOI, `issued` from the portal (never persons, never `modified`), a `date` column without a year counts as missing, OpenAIRE ids matched by id, a portal 404 is an answer and other errors are asked again |
| `unit/test_eufarmbook_dates.py` | EF1 to EF5 | step 5: the contribution's own date from the API page (not a related contribution's), CREATED ON text read whole ("Oct 31, 2023") and parsed, "Oct 31" alone is no date, a re-harvest updates the `date` column without blanking it, a repaired date must match the stored month and day |

| `db/conftest.py` | | starts a private PostgreSQL cluster in a temp folder (or uses `TEST_DATABASE_URL`), loads `Migration/validate_schema.sql` plus minimal `harvest.*` tables, removes it at the end |
| `db/test_dry_run.py` | X1, D44 to D48 | a read-only session refuses INSERT; a dry run of steps 13 to 16 changes no row, table, column or index; log, report and `status.json` are written; counts add up; step 15 feeds step 16; dry runs are read-only by default and `--no-read-only` is visible in the report |
| `seed/seed.sql` | | synthetic rows only: 5 DOI-vs-versioned-DOI pairs (R1), 5 DOI-vs-OpenAIRE pairs (R2), 5 look-alikes that must not merge (Zenodo series, Practice Abstracts), dirty text, languages, subjects, one harvest item, spatial boxes |
| `db/test_full_dry_run.py` | D1 to D47 | one full dry run of all 47 steps in a **sandbox copy of the repo** with web access blocked: every step has its expected status (table inside the file), no row/table/column/index changes, log, report and `status.json` exist, counts add up, step 15 finds exactly the 10 seeded duplicate groups, the real `data/` files are untouched |
| `unit/test_runner_safety.py` (X8) | X8 | `--limit` output goes to `_limit_run` |

| `unit/test_cleanup_rules.py` | CR1 to CR15, LG1 to LG5 | HTML and entities, spaces, mojibake, legitimate accents, control characters, edge pipes, idempotence; empty/non-string scan input; list and JSON-list cleaners; language codes to names and stability on a second run |
| `unit/test_runner_behaviour.py` | RP2 to RP8 | fake step scripts: skipped in dry run, runs live, failure stops / `--keep-going` continues, read-only error is `OK (read-only)`, host masked in the log, timeout kills the step, `--only` and `--stage`, `status.json` |
| `db/test_cleaning_steps.py` | LG5 to LG8, SB1, SB8, AB1 to AB4, X7 | language and subject cleaners and the abstract filler on the seed: dry run writes nothing, `--commit` makes a backup table first, second run is stable, recovery only fills `Unknown`, real abstracts are kept. SB1 is an expected failure (open issue 4) |

| `unit/test_subjects_and_types.py` | SB2 to SB7, RT1 to RT5 | subject label cleaning (trim, HTML, unbundle, numeric prefixes, noise, idempotent); DOI extraction; Crossref then DataCite lookup with a fake HTTP session; `decide()` gives msp / ogc / neither / unresolved |
| `unit/test_subjects_and_types.py` (RT6) | RT6 | a DOI already in the registry cache is not looked up again; the cache is updated |
| `db/test_cleaning_steps.py` (RT7, RT8) | RT7, RT8 | OGC type update: dry run changes nothing (the UPDATE runs and is rolled back); `--execute` makes a `records_backup_ogc_types_*` table first and changes only `ogc` rows |
| `db/test_dedup_commit.py` (X9) | X9 | a failing group in step 16: seen to fail for the right reason, and it takes the earlier good groups of the batch with it (strict xfail) |
| `unit/test_verify_diff.py` (VD4 to VD7) | VD4 to VD7 | residual tag, residual double space, introduced mojibake (pre-existing is info only), illegal target/field |
| `db/test_dedup_commit.py` | X10, LG7 | step 16 with a real commit removes exactly the 10 seeded duplicates, keeps both sources on the survivor, leaves 0 orphan links, makes a backup; a second language recovery run changes nothing |

| `db/test_full_dry_run.py` (D49, D50, X2) | D49, D50, X2 | `--limit 50` on step 35 writes to `_limit_run` and keeps the full file; step 8's dry run is under 60 s; a dry run with `--no-read-only` still changes nothing |
| `db/test_soilvoc_chain.py` | SoilVoc 25 to 32 | creates and loads the real SoilVoc tables in the throwaway database (with `MSP_ALLOW_NON_STAGE=1`); the three seeded subjects that match real `SoilVoc.ttl` concepts make steps 25, 26, 29 and 30 build real rows (5 links, 5 record links) and step 32 pass; without the override step 27 is refused; step 30 with no matching records writes an empty file |
| `db/test_api_replay.py` | API1 to API4 | a local HTTP server replays synthetic Solr, Crossref and DataCite replies: `--only-new` writes 3 new rows and skips 1 hash-known and 1 `validate.records`-known row with the documented log counts; `--dry-run` writes nothing; steps 8 and 20 read the recorded replies |
| `db/test_backfill_steps.py` | BF32 to BF41 | every Backfill step (33 to 43, except 36) does real work on the seed's dirty rows: rule self-check, messy scan labels, cleanup diff, typed analysis, verify PASS, abstract placeholder target, OpenAIRE tier D candidate through the local server, URL preview, one distribution insert, per-record URL-vs-distribution categories |
| `db/test_relink_step.py` | RL20 to RL25 | step 47 on its own `metadata` + `metadata_backup_*` schemas: dry run changes nothing; `--commit` relinks landcover/landuse by identifier (also through a `records_backup_*` snapshot), fills NULL event links and adds missing events, leaves gone records unlinked; a second run changes nothing; no backup schema means nothing to do |
| `db/test_landclass_step.py` | LC20 to LC25 | step 45 against a local fake Mistral server: dry run writes nothing and calls no API; `--commit` loads 99/52 classes with parents, carries a `metadata` label over by DOI-normalised identifier, leaves an existing row alone, classifies the rest (gate, cascade, single-child pass-down) and never sends a record without text; a second run makes no API call; the cache serves a rebuilt record with a new id; without a key it commits the carry-over and exits 1; `--source-db` carries over from another database's settings (`DB_*N`) |
| `db/test_doi_completer_step.py` | DC20 to DC27 | step 9 against a local fake Crossref / DataCite / OpenAIRE server: the dry run only reads the DB and saves the cache; `--commit` fills only missing date and authors, first source wins per field, the publisher goes to `doimetadata` only, a DOI found in a link is used, an item missing only a publisher is not asked; each source is asked only for what is still missing; cached answers need no request; failed requests are not cached; the real harmonizer (step 11) then writes `publication_date` and `record_person`, and no `record_organization`; no DB transaction is held open while the registries are asked; DC27: OpenAIRE-id and data.europa.eu items (a withdrawn dataset is cached, an item missing only authors is not asked) |
| `db/test_fill_validate_doi.py` | DC30 to DC32 | `fill_validate_from_doi_completer.py`: the dry run changes nothing; `--commit` sets only empty dates, links the added authors (an existing person reused by name), leaves title and language alone, a rerun changes nothing; `--undo` restores the state before |
| `db/test_eufarmbook_fix_dates.py` | EF10 to EF12 | `harvest_eufarmbook_contributions.py --fix-dates` against a fake API that answers 404 with the page, like the real one: the dry run writes nothing, `--commit` sets `date` and `dateCreated` only where the month and day agree, then the fill script carries the date into `validate` |
| `db/test_golden.py` | G1 to G5 | golden files for steps 15, 34, 35, 38 and 41 on the seed; `--update-golden` rewrites them, a mismatch prints a unified diff |
| `nightly/test_live_apis.py` | N1 to N3 | live Solr, Crossref/DataCite/OpenAIRE shapes; N3 runs a full dry run only when `NIGHTLY_RESTORED_DATABASE_URL` points at a restored copy (never stage) |
| `fixtures/data/` | | `OGC_records.json` (output of skipped step 17) and `eu_cap_practice_abstracts.json` (skipped step 6), tiny synthetic files copied into the sandbox `data/` so steps 12 and 19 run |

## Known failures on the seed (documented in `test_full_dry_run.py`)

Steps 7 (needs the live Solr API), 30 and 32 fail on purpose in the **full dry run**, because steps 27 and 28 (which create the SoilVoc tables) have no dry-run mode and are skipped. Steps 12 and 19 now pass thanks to the fixtures; step 26 now passes because the seed has SoilVoc-matching subjects. `test_soilvoc_chain.py` shows 26, 29, 30 and 32 pass once the tables exist. When one of them changes, the test fails until its line in the table is updated.

## Not covered yet (and why)

- N3 against a real restored copy: the test exists but skips unless `NIGHTLY_RESTORED_DATABASE_URL` is set; the repository never stores a dump or stage credentials.
- Steps 17 and 18 still use their recorded fixture / local files; no live OpenAlex or SoilWise catalogue calls are made in a pull request.

## Bugs found by the tests (all fixed 2026-12-03, each has a regression test)

| Bug | Fix | Test |
|---|---|---|
| `4 per 1000" initiative` became `per 1000" initiative` | `common/text_cleaning.py`: a leading number is removed only when it looks like a classification code (`01 ...`, `0101 ...`, `3103.12 ...`), not a single digit | `test_sb1_four_per_1000_label_is_kept` |
| `[Soil]` was deleted completely | the `[repo.code]` prefix is removed only when text follows it | `test_sb_square_bracket_label_is_unwrapped` |
| In step 16 one failing group undid the good groups before it (up to 100) | one `SAVEPOINT` per group; a failing group rolls back to its savepoint only | `test_x9_...` (fails with the old `conn.rollback()`, checked) |
| Step 30 crashed with `IndexError` when no record matched a concept | writes an empty CSV with the header | `test_build_record_soilvoc_with_no_matches_does_not_crash` |
| Backup table names had one-second resolution (two commits in one second failed) | names now end in `_%f` (microseconds) in the language, subject, dedup, resource-type and SoilVoc writers | the second-run tests no longer sleep |

Note: the first version of the X9 test failed for the wrong reason (group 2 never failed, so the bug was not proven). It now makes group 2 fail on purpose and was checked against the old code.

## Rules for new tests

- Build records in the test; never copy stage or dev data into the repo.
- Pure logic goes in a function that takes plain data (see `find_groups`, `filter_new`, `parse_progress`), so the test needs no connection.
- A test for a bug must fail without the fix (checked for the stage guard by removing it).
- Anything that writes files must write to `tmp_path`. A test that runs pipeline steps must use the `sandbox` fixture, never the real repo folders (an early probe overwrote real files in `data/` this way; they were restored from the backup).

## CI

`.github/workflows/pr.yml` runs `static`, then `unit` (with the coverage floor), then `db`, on every pull request and on pushes to `main`. On `main` the `promote` job then moves the branch `production`, which `git pushall` waits for before it pushes to CodeCommit (`deploy/README.md`). No database secrets are given to CI; the db job uses a disposable PostgreSQL 14 service container. `nightly.yml` runs the live N1 to N3 checks at 02:00 and opens or updates an issue on failure; it never blocks a pull request. `release.yml` runs every layer on a `v*` tag and publishes `pipeline_dfd.html`.

The coverage floor is 80% over `common/db.py`, `common/text_cleaning.py`, `Pipeline/run_pipeline.py`, `Harvesting/Solar_API/harvest_solr_records.py`, `Augmentation/Cleanning-Scripts/detect_duplicates.py` and `Augmentation/Backfill/cleanup/cleanup_rules.py` (configured in `pyproject.toml`).
