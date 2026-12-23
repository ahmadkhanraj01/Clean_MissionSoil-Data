# Augmentation

Improves data quality, before and after harmonization.

| Folder | When | Works on | Pipeline steps |
|---|---|---|---|
| `Enrichment/` | **before** Harmonize | `harvest.items`: missing abstracts (8); date and authors of DOI items, OpenAIRE ids and data.europa.eu datasets, the DOI completer (9). One-off `fill_validate_from_doi_completer.py` copies step 9's results into an already cleaned `validate` | 8 – 9 |
| `Cleanning-Scripts/` | after Harmonize | `validate.subjects`, `validate.records`, junctions | 13 – 16 |
| `Resource_Types/` | after Harmonize | `validate.records.resource_type` | 17 – 22 |
| `SoilVoc/` | after cleaning (13–16) | `validate.soilvoc`, `validate.record_soilvoc`, `validate.subjects.vocabulary_name` | 23 – 32 |
| `Backfill/` | after cleaning (13–16) | `validate.records` (`title`, `abstract`, `raw_metadata`, `url`), `validate.distributions` | 33 – 43 |
| `Crossborder/` | after cleaning (13–16) | `validate.records.spatial` → `validate.record_crossborder` | 44 |
| `LandClass/` | after cleaning and Backfill, before the migration | `validate.records` (title, abstract) → `validate.record_landcover`, `validate.record_landuse`, both type lists | 45 |

Every script that writes to the DB either has a dry run that is the **default** (`--commit` / `--execute` to apply), or takes `--dry-run`. The ones that change `validate` create a timestamped backup table before they commit.

`Backfill/` holds the abstract, messy-text and URL backfills with their reports and undo tooling. Its writers use the same dry-run-by-default rule (`--apply`) and write a before-image first. See [`Backfill/README.md`](Backfill/README.md).

`SoilVoc/` (copied from `soil-vocabs/tasks`) works differently: its builders (steps 23–26, 29, 30, 32) only read the DB and write CSV/JSON, and the three writers (steps 27, 28, 31) have no dry run, so read their CSV outputs before running them. `load_record_soilvoc.py` backs up `validate.subjects` first and refuses any DB except `msp-kh-stage`. See [`SoilVoc/README.md`](SoilVoc/README.md).

`Crossborder/` (copied from `K2X/polygons`) has a `--dry-run` that only reads (read-only session) and prints the counts. A live run is one transaction: create the table if needed, upsert every record, delete rows from older runs, verify, or roll everything back. See [`Crossborder/README.md`](Crossborder/README.md).

`LandClass/` (copied from `K2X/landcover-landuse-classifier`, without its Streamlit UI) is a dry run unless `--commit`; the dry run only SELECTs and calls no API. Labels already in `metadata` are carried over by identifier and earlier model answers come from a score cache, so only new records are sent to Mistral (it needs `MISTRAL_API_KEY`). See [`LandClass/README.md`](LandClass/README.md).

`Backfill/` (copied from `SoilWise_metadata_backfill`, without `crosscheck/`) is a dry run unless `--apply`. Each write takes a before-image or saves the inserted ids, runs in one transaction and checks the row count. The text-cleanup apply stays manual, because a person must sign off the diff. See [`Backfill/README.md`](Backfill/README.md).
