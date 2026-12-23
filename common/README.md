# common

Shared code imported by every script. Each script starts with a small bootstrap block. It finds this folder, puts the repo root on `sys.path` and imports `common.db`, which loads `.env`. So scripts work from any directory.

| File | Purpose | DB / file operations |
|---|---|---|
| `db.py` | Loads `<repo>/.env`. Normalises variable names: `DB_*`, `DB_*1` or `POSTGRES_*` all work, and both spellings are set afterwards. Provides `get_connection(dbname=None, search_path=None, **overrides)`, `db_config()`, `db_url()`, `default_schema()`, and `DATA_DIR` / `ROOT_DIR`. With `MSP_READ_ONLY=1` every connection is read-only (`PGOPTIONS=-c default_transaction_read_only=on`). | Reads `.env`. Opens connections; no queries itself |
| `record_keys.py` | `norm_key(identifier)` (DOI prefix, case and trailing punctuation removed) and `build_id_map(old_rows, new_rows)`: matches records across a rebuild by identifier, exact before normalised, ambiguous keys left out. Used by `Migration/relink_metadata_links.py` (step 47) and `Augmentation/LandClass/` (step 45) | none |
| `database.py` | Helpers used by the harvesters (from `msp-harvester/utils/database.py`). `dbInit()` now uses `get_connection()`. | see below |
| `utils.py` | DOI / PID helpers: `doi_from_url`, `url_from_pid`, `pid_from_url`, `pid_type`, `is_doi`, a generic `to_schema_org` field mapper, and `require_results(count, what)`: exit 1 when a harvester ends with nothing | none |
| `cordis.py` | CORDIS project client used by steps 3 and 4. The EURIO SPARQL endpoint now requires an EU Login session, so it reads the public `?format=json` export plus the factsheet HTML for participants. Returns rows shaped like the old SPARQL bindings. | HTTP GET (CORDIS) |
| `text_cleaning.py` | `clean_keyword_text()` + `VALID_2_CHAR_KEYWORDS`: the keyword cleaner shared by the Solr mapper and `clean_stage_subjects.py` (one copy; the two originals were identical) | none |
| `sources.py` + `source_aliases.json` | `canonical_source(name)`: one name per source in `validate.sources`. Ignores case, spaces, `http(s)://`, `www.` and a trailing `/`, then maps the variants listed in `source_aliases.json` (e.g. `data.erupa.eu`, `https://data.europa.eu/` → `data.europa.eu`). `similar_sources()` finds look-alike names for a warning; it never merges by itself. Used by `Harmonize/harmonize_all_to_validate.py` | reads `source_aliases.json` |
| `config.py` | Data paths, SoilWise Solr / OGC URLs, `RECORD_TYPES`, `PAGE_LIMIT`, `REQUEST_DELAY` (used by `fetch_soilwise_records.py`). `SOLR_SEARCH_URL` and `CATALOGUE_ITEMS_URL` can override the two URLs for tests | none |
| `keyword_matching.py` | `matchCountryUri(label)` → EU country URI | reads `utils/country_data.json` (not in the repo; nothing imports this module at the moment) |

## `database.py` operations

| Function | Table | Operation |
|---|---|---|
| `dbQuery(sql, params, hasoutput)` | any | runs one statement on a new connection (SELECT returns rows; otherwise commits). On error it prints the statement and raises (before 2026-12-23 it returned `None`, so a step could fail and still look OK) |
| `dbUQuery(sql)` | any | runs and commits one statement; raises on error |
| `insQry(table, values, cur)` | any (e.g. `harvest.items`) | INSERT … `ON CONFLICT DO NOTHING` on an open cursor |
| `insertSQL(table, fields, values)` | any | INSERT … `ON CONFLICT DO NOTHING`, own connection; raises on error |
| `insertRecord(...)` | `harvest.items`, `harvest.item_duplicates` | INSERT into both (not used by the current scripts) |
| `hasSource(label, ...)` | `harvest.sources` | SELECT, then INSERT if missing (used by the CORDIS harvester; the table does not exist on stage) |
| `reset(source)` | `harvest.items` | **DELETE** all items of one source (not called by any script) |
