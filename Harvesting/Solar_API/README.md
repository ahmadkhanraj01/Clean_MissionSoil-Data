# Harvesting/Solar_API

The SoilWise catalogue (Solr) aggregates records from OpenAIRE, BonaRes, CORDIS, Impact4Soil, data.europa.eu and others. This folder harvests the whole catalogue and stores each record as standard schema.org JSON-LD.

---

## `harvest_solr_records.py` (pipeline step 7)

**Purpose:** pages through the Solr search API (default 500 records per page). Each document is converted to schema.org with `solr_schema_mapper.py`. The table columns are derived from the schema.org object: item type, title, language, date, project, and the primary provider as `source`. Rows are upserted into `harvest.items` on their MD5 hash, so reruns are idempotent.

| Direction | Source / target | Details |
|---|---|---|
| Input | `https://catalogue.soilwise-he.eu/search-api/solr/search` | paginated `*:*` query |
| Output | `harvest.items` | `resulttype='schema.org'`, `source` = primary provider |

`SOLR_SEARCH_URL` can point the script at a local reply server for tests; the default stays `https://catalogue.soilwise-he.eu/search-api/solr/search`.

**Database operations**

| Table | Operation | Columns | Conflict handling |
|---|---|---|---|
| `harvest.items` | INSERT (batch per page, `execute_values`) | `identifier, identifiertype, uri, resultobject, resulttype, itemtype, title, source, language, date, project, hash, insert_date, updated_date` | `ON CONFLICT (hash) DO UPDATE SET resultobject, resulttype, itemtype, title, source, language, date, project, updated_date = NOW()` |

Without `--only-new` there are no DB reads. One commit per page. With `--dry-run` it only fetches and maps.

**Bringing only new records (`--only-new`, added 2026-12-02).** Without it, every run downloads all Solr records and the upsert (`ON CONFLICT (hash) DO UPDATE`, hash = md5 of `identifier:source`) overwrites the rows already in `harvest.items`, including abstracts that step 8 filled in. Duplicates are not created, but nothing is skipped either. With `--only-new` each page is checked before it is written, and a record is skipped when:
1. its hash is already in `harvest.items`, or
2. its identifier is already in `validate.records` (compared in lower case; DOIs without `doi.org/` prefix and without a `.v2` / `/v3` version suffix).

`--only-new --dry-run` counts and writes nothing, so run it first:

```
python Harvesting/Solar_API/harvest_solr_records.py --dry-run --only-new --limit 1000
python Harvesting/Solar_API/harvest_solr_records.py --only-new
```

Checked on stage 2026-12-02: Solr has 43,736 records, `validate.records` has 33,566. In the first 1,000 Solr records, 762 were already in `validate.records` and 238 were new. "New" means a new identifier: the same work under another identifier (OpenAIRE id vs DOI) is not caught here; step 15 (`detect_duplicates.py`) finds those afterwards.

After harvesting, load into `validate` with `Harmonize/harmonize_all_to_validate.py --missing-only`. Without that flag the harmonizer updates existing records (overwriting cleaned titles, languages and URLs with the raw harvest values) and re-inserts their distributions.

**Run**
```bash
python Harvesting/Solar_API/harvest_solr_records.py --dry-run --limit 1000
python Harvesting/Solar_API/harvest_solr_records.py
python Harvesting/Solar_API/harvest_solr_records.py --batch-size 200
```

When Solr answers an HTTP error twice in a row, the script stops with exit code 1 and says how many records it had read (before 2026-12-23 it reported a completed harvest). Batches already committed stay; a rerun is safe.

> **Known issue on `msp-kh-stage`:** `harvest.items` has no `updated_date` column there, so the INSERT fails. Either add the column (`ALTER TABLE harvest.items ADD COLUMN updated_date timestamp`) or remove it from the statement.

---

## `solr_schema_mapper.py` (library, no CLI)

**Purpose:** a crosswalk from a raw Solr document to schema.org JSON-LD that keeps every field. It is imported by `harvest_solr_records.py`.

| Function | Does |
|---|---|
| `solr_to_schema_org(doc)` | Full conversion: name, description, creator/contributor, keywords, links → `distribution`, dates, spatial, funding/projects, license, language |
| `extract_source(doc)` | Primary provider (first entry of `sources`, lower-case) |
| `extract_identifier_and_type(doc)` | Normalises the identifier (strips `https://doi.org/`, `doi:`) and returns `doi` / `url` / `other` |
| `extract_uri(doc, identifier)` | Landing URL (DOI resolver or Solr record URL) |
| `clean_project_name(value)` | Decodes JSON-encoded project values; drops noise like `-`, `null`, `n/a` |
| `clean_keyword_text(text)` | Re-exported from `common/text_cleaning.py` |

There are no database or file operations.


`--only-new` logic lives in `norm_key()` and `filter_new(rows, in_harvest, known_keys)`. Tests: `tests/unit/test_only_new.py`.
