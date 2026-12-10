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
