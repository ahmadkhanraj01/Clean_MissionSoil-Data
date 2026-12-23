# Augmentation/Enrichment

Fills gaps in harvested records using external registries, **before** they are harmonized.

## `enrich_missing_abstracts.py` (pipeline step 8)

**Purpose:** finds `harvest.items` records that have a DOI but no abstract. It asks **Crossref → DataCite → OpenAlex**, in that order, for the abstract: the first registry with one wins. Crossref JATS XML is stripped, and OpenAlex's inverted index is rebuilt into text. The abstract is then written back into the record's JSON.

**How it stays fast** (2026-12-10; before, a full run took about 2.5 h and a rerun repeated every miss):

| | |
|---|---|
| Miss cache | `data/enrich_abstracts_cache.json` keeps every DOI that all three registries answered without an abstract. Those DOIs are skipped for `--recheck-days` (default 30). Errors (network, 429/5xx after retries) are never cached, so they are looked up again next run |
| One lookup per DOI | records that share a DOI share one lookup |
| Lists | Crossref is asked 100 DOIs per request (`/works?filter=doi:a,doi:b`), DataCite 100 (`/dois?query=doi:"a" OR doi:"b"`), OpenAlex 50 (`/works?filter=doi:a\|b`). DataCite is asked only for DOIs Crossref did not return (a DOI has one registration agency) |
| Same answers as one by one | a DOI missing from a Crossref or OpenAlex list reply gets a single-work lookup (it follows alias and merged DOIs the list filter does not match), in the same Crossref → DataCite → OpenAlex order. DOIs with `,` `\|` or other odd characters use the per-DOI chain. `--no-batch` runs the per-DOI chain for everything |
| Limits | one `requests.Session` per thread, retries on 429/5xx (Retry-After respected), at most 3 concurrent requests each to Crossref and OpenAlex, and a shared pace per registry (Crossref lists 3/s, Crossref single 10/s, DataCite 8/s, OpenAlex 8/s) |

Full dry runs on `mydb` (2026-12-10, 10,458 records / 8,278 DOIs left without an abstract): the first run took 1,381 s (DataCite still one by one and answering 429; 902 errors, retried next run), found 34 abstracts the old run had missed and cached 7,351 misses. The second run (DataCite in lists) took 58 s, skipped the cached misses, had 0 errors and found 66 more. The 2026-12-09 run took 9,046 s.

Checked on `mydb` (2026-12-10) with 600 DOIs that the old run had enriched and 400 it had not: the list mode gives the same abstract and registry as the per-DOI chain wherever both got an answer, in about 80 s (the old script needed about 270 s per 1,000 DOIs on 2026-12-09, and the per-DOI chain with 12 threads about 530 s, with 309 rate-limit errors). 149 of the 600 now get the Crossref or DataCite text where the old run stored the OpenAlex one: the old run sent 12 parallel requests with no retry, Crossref allows 3, so many Crossref/DataCite answers were 429s counted as "not found".

| Direction | Source / target | Details |
|---|---|---|
| Input | `harvest.items` | rows with `identifiertype='doi'`, `resulttype` in (`schema.org`, `json`), and an empty `abstract` in `resultobject` |
| Input | `api.crossref.org`, `api.datacite.org`, `api.openalex.org` | see above |
| Input/Output | `data/enrich_abstracts_cache.json` (`--cache`) | `{doi: {"result": "none", "checked": "YYYY-MM-DD"}}`; written in dry runs too (it only holds registry answers). Delete it to start over |
| Output | `harvest.items` | `resultobject` with the abstract added |

For tests, `CROSSREF_API`, `DATACITE_API` and `OPENALEX_API` are URL templates with a `{doi}` placeholder, `CROSSREF_WORKS_API`, `DATACITE_WORKS_API` and `OPENALEX_WORKS_API` the list endpoints; leave them unset to use the public registries. `ENRICH_RETRY_BACKOFF=0` and `ENRICH_PACE=0` switch off the waits.

**Database operations**

| Table | Operation | Columns | Details |
|---|---|---|---|
| `harvest.items` | SELECT | `hash, identifier, source, resultobject` | filtered as above, optional `--source`, `--limit` |
| `harvest.items` | UPDATE (batch, `execute_values`) | `SET resultobject, insert_date = NOW()` | `WHERE hash = …`, written after each phase |

```bash
python Augmentation/Enrichment/enrich_missing_abstracts.py --dry-run --limit 100   # looks up, writes nothing to the DB
python Augmentation/Enrichment/enrich_missing_abstracts.py --source openaire
python Augmentation/Enrichment/enrich_missing_abstracts.py --ignore-cache          # look up cached misses again
python Augmentation/Enrichment/enrich_missing_abstracts.py --no-batch              # old per-DOI chain
```

Tests: `tests/unit/test_enrich_batch.py` (lists, cache, same winner as the chain) and API3/API5–API7 in `tests/db/test_api_replay.py` (recorded replies, cache, 429 retry).

Changes from the original:
- It used to be hard-wired to `msp-kh-dev`; it now uses `.env`.
- It used to crash on YAML items (CORDIS / EU CAP have `identifiertype='doi'` but YAML payloads). It now only reads JSON payloads. This was verified read-only on `msp-kh-stage`: 0 records currently need an abstract.

## `complete_doi_metadata.py` (pipeline step 9, the DOI completer)

**Purpose:** many harvested items have a DOI and little else. The OpenAIRE items from the SoilWise Solr API (step 7) carry no date and sometimes no author, so on dev only 69 of 26,713 OpenAIRE records had a `publication_date` (2026-12-18). This step asks the DOI's registry for the **date and the authors** and adds them to the item, so step 11 (`harmonize_all_to_validate.py`) fills `validate.records.publication_date` and `record_person`. Its parser already reads the schema.org keys `datePublished` and `author`; it did not need a change.

Ported from SoilWise `harvesters-main/doi-completer/doi-completer.py` (read, not changed). What changed:

| Original | Here |
|---|---|
| reads `harvest.vw_unique_harvest_items` (not on dev or stage) | reads `harvest.items` |
| OpenAIRE Graph one DOI per request, 500 items per run | Crossref, then DataCite, then OpenAIRE, in lists; every item; each source only for what is still missing |
| inserts the OpenAIRE record as a **new** `harvest.items` row (source `OPENAIRE`): a second copy of the record | patches the item itself; nothing is overwritten |
| doi.org fallback fetched, but its answer was never stored | DataCite answers are used (Zenodo, PANGAEA, BonaRes, … datasets) |
| no dry run | dry run by default (`--commit` to write); `--limit`, `--source` |

**Which items:** `resulttype = 'schema.org'`, no `error`, with a DOI: the identifier, or else the **one** DOI among the `url`, `sameAs` and distribution links (none if there are two different ones). The identifier itself is never changed. An item is completed when it lacks `datePublished` (and a `date` column that starts with a year, as the harmonizer's `parse_date` needs; EU-FarmBook stored `"Oct 31"`) or `author` / `creator`. **Project items** (`additionalType` project: the CORDIS projects) are left out: their DOI is a Crossref grant record whose date is the project start.

**Items without a DOI (added 2026-12-18).** On dev 4,048 data.europa.eu and 1,303 OpenAIRE records had no date, and SoilWise Solr has none for them either (only `date_harvest`; checked on the São Paulo record and two data.europa.eu datasets). The original sources do:

| Identifier | Asked | Gives | Notes |
|---|---|---|---|
| OpenAIRE id, `50\|od______2101::<32 hex>` | OpenAIRE Graph by id (`id=a&id=b`, 10 per request, same pace as the DOI lookups) | date, authors (same rules as for DOIs) | sample of 40: 35 found, 14 with a date |
| data.europa.eu dataset URI, `http://data.europa.eu/88u/dataset/<id>` | the portal's hub API, `api/hub/search/datasets/<id>`, one per request (4/s; its SPARQL endpoint answers 403 to scripts, and the hub API answers 403 to the `MissionSoilHarvester` User-Agent, so these requests go with the library default `python-requests/x`) | `issued` (DCAT `dct:issued`) as the date; the publisher, an organisation, only into `doimetadata` | no persons, so an item missing only authors is not asked; `modified` is not used. 404 = dataset withdrawn: cached as answered. Sample of 10: 6 with `issued` |

A DOI link still wins over the OpenAIRE id. Cache keys `openaire:<id>` and `dataeuropa:<id>`; `doimetadata` gets `id`, `id_scheme` (`openaire` / `data.europa.eu`) and `id_from` instead of `doi` and `doi_from`. `--no-openaire` leaves out both OpenAIRE lookups, `--no-dataeuropa` the portal. The fill script below brings the results into an already cleaned `validate`.

**What is written:** only missing keys, as schema.org: `datePublished` (`YYYY`, `YYYY-MM` or `YYYY-MM-DD`) and `author` (`[{"@type": "Person", "name": "Family, Given"}]`, at most 100, no repeats). Not persons, so never authors: Crossref `name`-only entries and DataCite organisational creators (consortia), and OpenAIRE authors without surname and given name (OpenAIRE lists "European Environment Agency" that way, three times on some EEA DOIs). Dates in the future or before 1500 are dropped, so the next registry can answer (seen on dev: Mendeley Data 2027, DANS 2028-01-30, NRCT 2565, a Buddhist-calendar year).

**The publisher is not written into the record.** The harmonizer turns a schema.org `publisher` into a `record_organization` link, and in `validate` those links are research organisations (ZALF 754, EEA 226, Kiel University 68 …). The registry publisher is the repository or publishing house (Zenodo, Elsevier BV, MDPI AG): written in, it would become the most-linked organisation of thousands of records. It is kept in `harvest.items.doimetadata` instead: `{"doi", "doi_from": "identifier" | "link", "completed", "publisher", "sources": {field: registry}}`.

| | |
|---|---|
| Order | Crossref (100 DOIs per request, `filter=doi:a,doi:b`), DataCite (100, `query=doi:"a" OR doi:"b"`), OpenAIRE Graph (10 per request, its limit: `pid=a&pid=b`). The first registry with a value wins, per field. A registry is asked only for DOIs still missing a date or authors; a publisher is kept from whichever registry answered. OpenAIRE is last because it merges versions: a DOI that two of its results share is not used |
| Pace | Crossref 3/s, DataCite 8/s, OpenAIRE 1.5/s (it allows 7,200 requests an hour); retries on 429/5xx with Retry-After |
| Cache | `data/doi_completer_cache.json` (`--cache`): `{doi: {"checked", "fields", "sources"}}` for every DOI that was answered, with or without fields. DOIs are looked up 2,000 at a time and the cache is saved after each block, so a stopped run keeps what it asked. Not asked again for `--recheck-days` (default 30), but its answer is still applied, so a re-harvest that overwrites `resultobject` is completed again without requests. Failed requests are never cached. Written in dry runs too (public registry answers only), so the `--commit` run after a dry run needs no lookups |

**Checked on dev (2026-12-18, read-only):**
- 378 DOI items whose source already gives a date and authors (OpenAIRE 54, BonaRes 86, EJP Soil 131, EEA 107), looked up as if both were missing. Authors share a surname with the source's for 357 of 367; the others were the OpenAIRE organisations, now dropped. Dates agree on the year for 345 of 376 (12 more within a year). Where they differ the source is usually the wrong one: OpenAIRE's own `date` (mostly `YYYY-12-08`, 48 times 2024-12-08) gives a 2009 *Forest Ecology and Management* paper 2022-03-06, where Crossref has 2009-03. Existing values are never overwritten, so those stay as they are.
- 400 random items that need completing (324 OpenAIRE, 73 Impact4Soil), patched in memory and parsed with the real `parse_schema_org`: a `publication_date` for 398 instead of 0, persons for 398 instead of 381, 0 organisations added; Crossref answered 270, DataCite 143, OpenAIRE 2.

| Direction | Source / target | Details |
|---|---|---|
| Input | `harvest.items` | see above |
| Input | `api.crossref.org/works`, `api.datacite.org/dois`, `api.openaire.eu/graph/v2/researchProducts`, `data.europa.eu/api/hub/search/datasets` | `CROSSREF_WORKS_API`, `DATACITE_WORKS_API`, `OPENAIRE_API`, `DATAEUROPA_DATASETS_API` point them elsewhere for tests; `DOI_COMPLETER_PACE=0` and `DOI_COMPLETER_BACKOFF=0` switch the waits off |
| Input/Output | `data/doi_completer_cache.json` | above |
| Output | `harvest.items` | `resultobject` with the missing date and authors, `doimetadata` |

**Database operations**

| Table | Operation | Columns | Details |
|---|---|---|---|
| `harvest.items` | SELECT | `hash, identifier, source, resultobject, date` | `resulttype = 'schema.org'`, no `error`, optional `--source` |
| `harvest.items` | UPDATE (batch, `execute_values`) | `SET resultobject, doimetadata` | `WHERE hash = …`, `--commit` only, one commit per 500 items |

```bash
python Augmentation/Enrichment/complete_doi_metadata.py                       # dry run: lookups + cache, DB only read
python Augmentation/Enrichment/complete_doi_metadata.py --commit              # write (after a dry run: no lookups)
python Augmentation/Enrichment/complete_doi_metadata.py --limit 200 --source bonares
python Augmentation/Enrichment/complete_doi_metadata.py --no-openaire --ignore-cache
python Augmentation/Enrichment/complete_doi_metadata.py --no-dataeuropa                # DOIs and OpenAIRE ids only
python Pipeline/run_pipeline.py --run --live --only 9 10 11 12                # then harmonize again
```

Step 11 re-harmonizes every item and updates `publication_date`; new persons are linked, existing links stay. Tests: `tests/unit/test_doi_completer.py` (DC1–DC18) and `tests/db/test_doi_completer_step.py` (DC20–DC27, with a fake registry server and the real harmonizer; DC26: no DB transaction is held open during the lookups; DC27: OpenAIRE ids and data.europa.eu datasets).

The script reads its items and **closes the DB connection before the lookups**: on dev (2026-12-18) a connection left idle in transaction for the 25 minutes of lookups was dropped by the network without notice, and the final ROLLBACK hung on the dead socket. `--commit` writes on a fresh connection.

### `fill_validate_from_doi_completer.py` (one-off, not a pipeline step)

Step 11 upserts title, abstract, resource_type, language, license, url, spatial and raw_metadata of every record with the raw harvest values. In a full run that is fine (steps 13–43 follow); on a database that was already cleaned, rerunning 10–12 alone would undo the language cleaning, the resource-type fixes and the Backfill work, and bring back records the dedup removed. This script brings step 9's results into such a `validate` instead: `publication_date` and `resource_creation_date` only where NULL, the added authors into `persons` (reused case-insensitively by name, like the harmonizer) and `record_person`. Nothing else. Since 2026-12-18 the dates come from any harvest item, not only those step 9 completed, by the harmonizer's rules: `publication_date` ← `datePublished`, else the `date` column; `resource_creation_date` ← `dateCreated`, else that date. That also carries the EU-FarmBook dates repaired by `harvest_eufarmbook_contributions.py --fix-dates`. No step clears a date on purpose (checked: nothing outside the harmonizer writes either column), so a date the harvest has and the record lacks is always a lag. The dry run counts the dates per harvest source. Dry run by default; `--commit` writes one transaction and an undo file (`data/backups/fill_validate_doi_<ts>.json`, `--backup-dir`); `--undo <file>` reverses it. Tests: `tests/db/test_fill_validate_doi.py` (DC30–DC32), `tests/db/test_eufarmbook_fix_dates.py` (EF12).

| Table | Operation | Columns | Details |
|---|---|---|---|
| `harvest.items` | SELECT | `doimetadata` | the authors step 9 added (`doimetadata` set) |
| `harvest.items` | SELECT | `identifier, source, resultobject, date` | every schema.org item, for its dates |
| `validate.records` | SELECT, then UPDATE | `publication_date`, `resource_creation_date`, `updated_at` | matched by `identifier`; a date is set only where it is NULL |
| `validate.persons` | SELECT, INSERT | `id, name` | names not yet there (case-insensitive) |
| `validate.record_person` | INSERT | `id, record_id, person_id` | `ON CONFLICT (record_id, person_id) DO NOTHING` |

```bash
python Augmentation/Enrichment/fill_validate_from_doi_completer.py            # dry run, SELECTs only
python Augmentation/Enrichment/fill_validate_from_doi_completer.py --commit
python Augmentation/Enrichment/fill_validate_from_doi_completer.py --undo data/backups/fill_validate_doi_<ts>.json
```

**Run on dev, 2026-12-18.** Step 9 `--commit` (from the dry run's cache, no API calls, 1.5 min): 28,589 of 38,345 schema.org items completed (28,587 dates, 1,356 author lists); checked against a file backup taken before (`data/backups/harvest_items_schemaorg_before_step9_20261218_124049.jsonl.gz`): no existing key changed, only `datePublished` / `author` added. Then this script `--commit`: records with a `publication_date` 2,193 → 30,488 of 39,008; 1,308 records got 6,140 author links (3,699 new persons, 1,398 existing reused); title, abstract, language, resource_type, url and raw_metadata of all records unchanged (same checksum before and after); organisations unchanged. 21 completed items have no `validate` record (removed by dedup). Undo file `data/backups/fill_validate_doi_20261218_125317.json`. `metadata` is not updated until the migration (step 46) runs.

**Run on dev, 2026-12-22 (items without a DOI and EU-FarmBook).** Backup first: `data/backups/harvest_items_schemaorg_before_dates_20261222_110025.jsonl.gz` (`hash`, `resultobject`, `doimetadata`, `date` of all 38,345 schema.org items). Step 9 dry run asked 1,268 OpenAIRE ids (485 with a date) and 3,988 data.europa.eu datasets (3,026 with an `issued` date; spread over 1930–2026, the most repeated day 109 times), about 20 min; then `--commit` from the cache: 3,511 items. `harvest_eufarmbook_contributions.py --fix-dates --commit`: 93 of 93. Compared with the backup: only those 3,604 items changed, and only `datePublished` / `author` added (EU-FarmBook: `dateCreated` and `date`). Then the fill script `--commit`: `publication_date` 30,489 → 34,092 of 39,008 records (data.europa.eu 3,026, OpenAIRE 484, EU-FarmBook 93); 82 author links on 31 records (77 new persons); the other columns unchanged (same checksum). Coverage now: data.europa.eu 76.1%, OpenAIRE 90.5%, EU-FarmBook 100%. Undo file `data/backups/fill_validate_doi_20261222_110800.json`. `metadata` follows at the next migration (step 46).
