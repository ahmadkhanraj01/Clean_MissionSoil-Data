# Harvesting/EUFarmbook

EU-FarmBook (eufarmbook.eu) hosts Horizon 2020 / Horizon Europe agricultural projects and their contributions: documents, videos and practice material. Both scripts drive a headless Chromium with Playwright and get past the site's Anubis bot check.

**Failing pages.** The site now and then answers a page with HTTP 500 "This page is temporarily unavailable"; seconds later the same page is fine. `common/eufarmbook.py` (`open_page`) opens every page for both scripts: it checks for a filled heading and tries again after 3, 10 and 30 s. The browser is restarted every 15 pages (`BrowserPage`), because it keeps memory of every page: one browser for a whole run reached the server's 2 GB limit on 2026-12-24 and was killed. A page that still fails is reported as `Error on …`, never read as an empty one. Until 2026-12-24 step 2 took such a page for the end of the list and stored 40 of 429 projects.

Setup: `pip install playwright && playwright install chromium`

Run order: **projects first**, then contributions. The contributions harvester reads the projects from the DB.

---

## `harvest_eufarmbook_projects.py` (pipeline step 2)

**Purpose:** lists all Horizon 2020 and Horizon Europe projects on EU-FarmBook, up to the last page in the pager, and compares the number with the "429 results" the site shows. For each one it takes the best grant ID it can find (DOI `10.3030/<grant>`, then the CORDIS URL, then a fallback) and upserts the project into `harvest.projects`.

| Direction | Source / target | Details |
|---|---|---|
| Input | `https://eufarmbook.eu/en/projects` | project cards and detail pages |
| Output | `harvest.projects` | `source='EU-FarmBook'`; `website` = the project's EU-FarmBook URL |

**Database operations**

| Table | Operation | Columns | Conflict handling |
|---|---|---|---|
| `harvest` (schema) | CREATE SCHEMA IF NOT EXISTS | n/a | n/a |
| `harvest.projects` | CREATE TABLE / UNIQUE INDEX IF NOT EXISTS | `idx_hrv_prj_grant_code (code, grantnr)` | n/a |
| `harvest.projects` | INSERT (batch, `execute_values`) | `code, title, funding, website, grantnr, source` | `ON CONFLICT (grantnr, code) DO UPDATE` |

**Run**
```bash
python Harvesting/EUFarmbook/harvest_eufarmbook_projects.py              # all projects
python Harvesting/EUFarmbook/harvest_eufarmbook_projects.py --max 5      # first 5 (testing)
python Harvesting/EUFarmbook/harvest_eufarmbook_projects.py --no-headless   # show the browser
```
There is no dry run. A project page that fails is printed and skipped; the script exits 1 when no project was scraped (site down, or the bot check blocks us).

---

## `harvest_eufarmbook_contributions.py` (pipeline step 5)

**Purpose:** for every EU-FarmBook project in `harvest.projects`, opens every page of its Contributions tab (10 per page) and then each contribution page that is not in `harvest.items` yet. It extracts title, description, type, language, authors, dates, file links and keywords, converts each contribution to schema.org JSON, and inserts it into `harvest.items`. Inserts happen per project, in one round-trip. A page that fails is printed and skipped; the script exits 1 when no contribution was scraped.

| Direction | Source / target | Details |
|---|---|---|
| Input | `harvest.projects` | rows with `source='EU-FarmBook'` or an `eufarmbook_url`, so also projects another step stored first |
| Input | `https://eufarmbook.eu/en/contributions/<id>` | contribution detail pages |
| Output | `harvest.items` | `source='EUFARMBOOK'`, `resulttype='schema.org'`, `itemtype` = contribution type (default `contribution`), `project` = grant number |

**Database operations**

| Table | Operation | Columns | Conflict handling |
|---|---|---|---|
| `harvest.projects` | SELECT | `code, grantnr, website` where `source='EU-FarmBook'` | n/a |
| `harvest.items` | INSERT (batch per project) | `identifier, identifiertype, uri, resultobject, resulttype, itemtype, title, source, project, date, hash` | `ON CONFLICT (hash) DO UPDATE SET resultobject, resulttype, date` (a missing new date keeps the old one) |
| `harvest.items` | `--fix-dates --commit`: UPDATE | `date`, `resultobject.dateCreated` | `WHERE hash = …`, only rows whose `date` does not start with a year |

**Run**
```bash
python Harvesting/EUFarmbook/harvest_eufarmbook_contributions.py
python Harvesting/EUFarmbook/harvest_eufarmbook_contributions.py --max-projects 3
python Harvesting/EUFarmbook/harvest_eufarmbook_contributions.py --max-new 200   # default 1500
python Harvesting/EUFarmbook/harvest_eufarmbook_contributions.py --refresh       # read stored ones again
python Harvesting/EUFarmbook/harvest_eufarmbook_contributions.py --no-headless
python Harvesting/EUFarmbook/harvest_eufarmbook_contributions.py --fix-dates            # repair stored dates: dry run, no browser
python Harvesting/EUFarmbook/harvest_eufarmbook_contributions.py --fix-dates --commit
```
**In batches.** The site has about 14,000 contributions (estimate of 2026-12-24) and one takes about 7 s, so a run reads at most 1,500 new ones, or for 5 hours when the site is slow, and the next run continues. Page 1 of every project comes first, then page 2, and so on, so every project is covered early. Reaching the limit is normal and gives no warning. Stored contributions are not read again without `--refresh`, so later changes on the site are not seen. A contribution without a title is not stored; the next run tries it again. Until 2026-12-24 only page 1 was read: at most 10 per project.

**Creation date (fixed 2026-12-18).** The page shows `CREATED ON Oct 31, 2023`. The label parser split every value at commas, and `text_after_label` kept the first part, so `"Oct 31"` was stored in `dateCreated` and the `date` column, with no year: no EU-FarmBook contribution got a `publication_date` (0 of 93 on dev, 1 of 1,367 on stage). The same code is in the original repo (`MissionSoil-Data/msp-harvester/`). Three fixes:
- The date now comes from the contribution API (`/api/contributions/<id>`), which the harvester already called for the file link: its `article:published_time` tag, else its JSON-LD `datePublished`, else the first `creationDate` (later ones belong to related contributions on the same page). Else the page's CREATED ON text, read whole and parsed. Stored as `YYYY-MM-DD`; the harmonizer reads the `date` column as `publication_date`.
- The API answers **HTTP 404 with the full page**. `if api_resp.ok` meant neither the file link nor anything else was ever taken from it. The body is now read whenever it holds the contribution's id.
- On a re-harvest, `ON CONFLICT` now also updates `date`. Before, it kept `"Oct 31"` even when `resultobject` was fixed.

`--fix-dates` repairs the items already in `harvest.items` from the API, without a browser: dry run unless `--commit`, 1 request a second, only rows whose `date` has no year. A date is used only when its month and day match the stored text (`"Oct 31"` → `10-31`). On dev (dry run, 2026-12-18) all 93 were found and all agreed. `fill_validate_from_doi_completer.py` then brings them into an already cleaned `validate`. Tests: `tests/unit/test_eufarmbook_dates.py` (EF1–EF5), `tests/db/test_eufarmbook_fix_dates.py` (EF10–EF12, with a fake API).

There is no dry run for the harvest itself. The `project` column links each contribution to its project, so the harmonizer can fill `validate.record_project`.
