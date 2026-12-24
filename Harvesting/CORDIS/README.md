# Harvesting/CORDIS

Enriches every project that has a grant number with its official metadata from the European Commission's CORDIS knowledge graph.

## `harvest_cordis_project_metadata.py` (pipeline step 4)

**Purpose:** reads all grant numbers from `harvest.projects` and fetches their public CORDIS metadata in batches of 10. Each project becomes an MCF YAML document (title, abstract, start/end dates, DOI `10.3030/<grant>`, partner organisations as `contacts`), which is stored in `harvest.items`.

CORDIS's EURIO SPARQL endpoint (`https://cordis.europa.eu/datalab/sparql`) now redirects to an EU Login page, so the client (`common/cordis.py`) uses two unauthenticated sources instead:

* `https://cordis.europa.eu/project/id/<grant>?format=json` — core fields (title, objective/teaser, acronym, dates, grant DOI).
* `https://cordis.europa.eu/project/id/<grant>` — the factsheet HTML, which is where the participating organisations (name, role, address, city, country, website) live.

| Direction | Source / target | Details |
|---|---|---|
| Input | `harvest.projects` | every numeric `grantnr`, once (not the internal `eufb-…` / `eucap-…` ids) |
| Input | `https://cordis.europa.eu/project/id/<grant>[?format=json]` | public JSON export + factsheet HTML per project |
| Output | `harvest.items` | one YAML item per project (`source='CORDIS'`, `resulttype='yaml'`, `itemtype='project'`) |
| Output | `harvest.sources` | registers `CORDIS` if it is missing |

**Database operations**

| Table | Operation | Columns | Conflict handling |
|---|---|---|---|
| `harvest.projects` | SELECT | distinct numeric `grantnr` | n/a |
| `harvest.sources` | SELECT, then INSERT if missing | `name, url, filter, type` | none |
| `harvest.items` | INSERT | `identifier, identifiertype, uri, resultobject, resulttype, hash, source, itemtype, title` | `ON CONFLICT DO NOTHING` (same MD5 hash = same YAML) |

One transaction per batch, committed after the batch. Each record has its own savepoint: one that fails is printed (`Error record …`) and skipped, the others are stored. The script exits 1 when no project at all was stored.

**Run**
```bash
python Harvesting/CORDIS/harvest_cordis_project_metadata.py
```
There are no flags and no dry run.

> **Known issue on `msp-kh-stage`:** `harvest.sources` does not exist there. `hasSource()` then fails and the script stops with `relation "harvest.sources" does not exist` before harvesting. Create the table or remove the `hasSource()` call before running it on stage.
