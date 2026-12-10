# Harvesting/EUCAP

EU CAP Network (eu-cap-network.ec.europa.eu): Horizon 2020 / Horizon Europe projects and their **Practice Abstracts**, which are short farmer-oriented summaries. The portal sits behind CloudFront and rate-limits aggressively (HTTP 429), so the scripts crawl politely: jittered pauses, rotating User-Agents, and backoff with retry. In step 6 a 429 or a timeout pauses **every** worker for the cooldown, not just the one that got it.

---

## `harvest_eucap_projects.py` (pipeline step 3)

**Purpose:** a single pipeline for EU CAP projects.
1. Scrapes the project pages: title, description, keywords (`a.chip--keyword`), website.
2. Resolves acronym, grant number and CORDIS URL. It uses the practice-abstracts JSON, if present, as a lookup, plus a built-in override table.
3. Upserts the projects into `harvest.projects`.
4. Builds MCF YAML and upserts it into `harvest.items` from the scraped page data. (CORDIS partner/metadata enrichment moved to `Harvesting/CORDIS` step 4: the old EURIO SPARQL endpoint now needs an EU Login session, and fetching every factsheet here would duplicate traffic and trigger CORDIS rate limits.)

| Direction | Source / target | Details |
|---|---|---|
| Input | EU CAP Network project search + detail pages | live scrape (default) |
| Input | `data/eu_cap_practice_abstracts.json` | optional lookup (project URL → grant / acronym / CORDIS) |
| Input | file passed with `--seed-json` | optional: use this project list instead of scraping |
| Input | `https://cordis.europa.eu/datalab/sparql` | no longer public; step 4 fetches the public CORDIS JSON + factsheet instead |
| Output | `harvest.projects` | `source='EU CAP Network'`, plus `keywords`, `description`, `cordis_url` |
| Output | `harvest.items` | `source='EU CAP Network'`, `resulttype='yaml'`, `itemtype='project'` |

**Database operations**

| Table | Operation | Columns | Conflict handling |
|---|---|---|---|
| `harvest` (schema) | CREATE SCHEMA IF NOT EXISTS | n/a | n/a |
| `harvest.projects` | CREATE TABLE IF NOT EXISTS; ALTER TABLE ADD COLUMN IF NOT EXISTS `keywords text[]`, `description text`, `cordis_url text`; UNIQUE INDEX `(code, grantnr)` | n/a | n/a |
| `harvest.items` | CREATE TABLE IF NOT EXISTS; UNIQUE INDEX `(hash)` | n/a | n/a |
| `harvest.projects` | INSERT (batch) | `code, title, funding, website, grantnr, source, keywords, description, cordis_url` | `ON CONFLICT (code, grantnr) DO UPDATE SET title, funding, website, source, keywords, description, cordis_url` |
| `harvest.items` | INSERT | `identifier, identifiertype, uri, resultobject, resulttype, hash, source, itemtype, title, project` | `ON CONFLICT (hash) DO UPDATE SET resultobject, resulttype` |
| both | SELECT count(*) | verification counts at the end | n/a |

One transaction for the whole run. With `--dry-run` it is rolled back at the end.

**Run**
```bash
python Harvesting/EUCAP/harvest_eucap_projects.py --dry-run --limit 5   # test, rolls back
python Harvesting/EUCAP/harvest_eucap_projects.py                       # scrape + write
python Harvesting/EUCAP/harvest_eucap_projects.py --seed-json data/eucap_projects_not_in_msp_testing.json
python Harvesting/EUCAP/harvest_eucap_projects.py --skip-cordis
```

---

## `harvest_eucap_practice_abstracts.py` (pipeline step 6)

**Purpose:** crawls the EU CAP project search (Horizon 2020 + Horizon Europe filter), opens every project page, and collects its Practice Abstracts: title, abstract, topics, contacts and URL. Each abstract is matched to a project in `harvest.projects` by acronym, grant number or normalised title. Progress is saved every 10 project pages and at the end (also after an error), so a rerun resumes where it stopped and only fetches projects that are not in the file yet.

Discovery reads the search listing 3 pages at a time and stops after 2 pages in a row bring no new project. The page count in the pager is not reliable: on 2026-12-03 it said 621 pages (the run spent its 30 minutes on them), on 2026-12-04 it said 45.

**When the portal's search is broken.** Sometimes the portal ignores the Horizon filter and the page number. It then answers the unfiltered list (6,208 projects, pager up to 620) and the same 10 projects for every page; this was seen on 2026-12-03 and 2026-12-10, also on uncached requests. The script checks for this by comparing page 1 with page 0. If they are the same, it waits 2 minutes and tries again, 3 times in all. If the listing is still broken, it stops with exit code 1 and leaves the output file untouched, so the runner shows FAILED instead of a quiet OK with only 10 projects. Run step 6 again later.

| Direction | Source / target | Details |
|---|---|---|
| Input | `harvest.projects` | `code, grantnr, title, funding, website` |
| Input | `data/eufarmbook_projects.json` | only as a manual fallback if the DB is unreachable |
| Input | EU CAP Network search + project pages | live crawl |
| Output | `data/eu_cap_practice_abstracts.json` (or `--output`) | list of abstracts with `project_acronym`, `project_grant_number`, `cordis_url` |

**Database operations**

| Table | Operation | Columns |
|---|---|---|
| `harvest.projects` | SELECT | `code, grantnr, title, funding, website` |

The script makes **no DB writes**; its output is a JSON file. `Harmonize/insert_eucap_practices.py` loads it into `validate`.

**Run**
```bash
python Harvesting/EUCAP/harvest_eucap_practice_abstracts.py
python Harvesting/EUCAP/harvest_eucap_practice_abstracts.py --max-pages 2 --max-projects 10 --delay 2.0
python Harvesting/EUCAP/harvest_eucap_practice_abstracts.py --output data/test_pa.json
```

`--delay` (default 1.0 s per worker) and `--concurrency` (default 8 parallel project pages) control the polite crawl; a 429 pauses all workers for 15 s, then 30 s, 45 s … on further attempts (5 attempts per page), a timeout for 5 s. Pages that still fail get one more pass at the end of the run, after 60 s and with 2 workers; any left are logged and picked up by the next run. `--discover-concurrency` (default 3) sets how many listing pages are fetched at once, `--save-every` (default 10) how often the JSON is written. Requests time out after 10 s to connect and 60 s to read (project pages are about 1.5 MB).

Tests: `tests/unit/test_eucap_discovery.py` (stop rule, shared cooldown, batched saves, resume, end-of-run retry pass).

Checked 2026-12-10 against the live portal, writing to a scratch file: a crawl from scratch read the 45 listing pages in 77 s and fetched 440 projects in 1,128 s in total. A DNS outage on this machine and 174 rate-limit answers made 27 pages fail, which two resumes then fetched (39 s for the last one). The result matched `data/eu_cap_practice_abstracts.json`: 9,930 of its 9,931 abstracts, with no field differences. The one missing project is no longer in the portal's listing.

---

## `enrich_eucap_practice_abstracts.py` (helper, run after step 6)

**Purpose:** fixes the practice-abstracts JSON in place. When EU CAP did not show a project's acronym or grant number, the script fills `project_acronym`, `project_grant_number`, `project_identifier` and `cordis_url` from a built-in title → project table.

| Direction | Source / target | Details |
|---|---|---|
| Input | `data/eu_cap_practice_abstracts.json` (or `--file`) | JSON list |
| Output | same file, rewritten | a backup is written first as `*.json.bak` (skip with `--no-backup`) |

There are **no database operations**.

**Run**
```bash
python Harvesting/EUCAP/enrich_eucap_practice_abstracts.py
python Harvesting/EUCAP/enrich_eucap_practice_abstracts.py --file data/other_pa.json --no-backup
```
There is no dry run, but the `.bak` copy lets you undo the change.
