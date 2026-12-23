# Augmentation/Resource_Types

Corrects `validate.records.resource_type` by comparing three sources: the MSP database, the SoilWise OGC catalogue, and the official DOI registries (Crossref / DataCite).

## Flow

```
SoilWise OGC API ──(17) fetch_soilwise_records ──► data/OGC_records.json
validate.records ──(18) fetch_msp_kh_records ────► data/msp-kh-dev.json
                                                        │
data/OGC_records.json ──────────────────────────────────┤
                                                        ▼
                             (19) compare_msp_vs_ogc_types ──► data/msp_type_mismatches.csv
                                                        │
             (20) resolve_types_from_doi_registries  (= notebook 05: Crossref/DataCite check)
                                                        ▼
                            data/msp_type_mismatches_with_correct_type.csv
                                │                                    │
            (21) update_resource_types_from_ogc     (22) resolve_neither_and_unresolved
                                │                                    │
                                └────────► validate.records.resource_type ◄┘
```

Steps 21 and 22 are **dry run by default** (`--execute` to apply) and create a backup table first.

---

## `resolve_types_from_doi_registries.py` (step 20)

**Purpose:** script version of notebook 05 (`notebooks/05_doi_registry_type_resolution.ipynb`, outputs cleared). For each mismatch row it extracts the DOI, asks Crossref and then DataCite for the registered type, maps it to a common class, and sets `correct_side`: `msp` / `ogc` (one side matches the registry; both match → `msp`), `neither` (registry answered, no side matches), `unresolved` (no DOI or no answer).

| Direction | Source / target | Details |
|---|---|---|
| Input | `data/msp_type_mismatches.csv` (`--infile`) | from step 19 |
| Input | `api.crossref.org`, `api.datacite.org` | 4 threads, retries on 429/503/504 |
| Cache | `data/registry_cache.json` | reruns only look up new or failed DOIs |
| Output | `data/msp_type_mismatches_with_correct_type.csv` | read by steps 21 and 22 |

For tests, `CROSSREF_API` and `DATACITE_API` are URL templates with a `{doi}` placeholder; leave them unset to use the public registries.

No database access. Writes only local files, so the dry run is the real run. Flags: `--email` (or `CROSSREF_EMAIL`, for the Crossref polite pool), `--workers`, `--limit`. The number 42 only reflects when it was added; the runner puts it between 17 and 18.

---

## `fetch_soilwise_records.py` (step 17)

**Purpose:** downloads the whole SoilWise catalogue, 50 records per page (about 720 requests, 20 minutes), for the comparison in step 19. There is no type filter: a search by type cannot find the records without a type (1,389 of 36,148 on 2026-12-23).

| Direction | Source / target | Details |
|---|---|---|
| Input | `https://repository.soilwise-he.eu/cat/collections/metadata:main/items` | paginated |
| Output | `data/OGC_records.json` | `{"features": [...]}`, read by `compare_msp_vs_ogc_types.py` |

A failed page is tried 4 times. The old file is replaced only by a complete download; otherwise it is kept and the script exits 1. A dry run skips this step, so step 19 then reads the file that is already there.

There are no database operations.
```bash
python Augmentation/Resource_Types/fetch_soilwise_records.py
```

---

## `fetch_msp_kh_records.py` (step 18)

**Purpose:** exports every record's identifier, title, abstract and resource type: the MSP side of the comparison.

| Direction | Table / file | Operation |
|---|---|---|
| Input | `validate.records` | SELECT `identifier, title, abstract, resource_type` ORDER BY identifier |
| Output | `data/msp-kh-dev.json` (or env `MSP_RECORDS_JSON`) | write file |

This is read-only on the DB. Verified on `msp-kh-stage`: 33,566 records exported.
```bash
python Augmentation/Resource_Types/fetch_msp_kh_records.py
```

---

## `compare_msp_vs_ogc_types.py` (step 19)

**Purpose:** matches each MSP record to an OGC feature, in this order:
1. identifier = OGC id
2. identifier found in the OGC link hrefs
3. same normalised title **and** the identifier in the links

It writes the rows where the MSP type differs from the OGC type.

| Direction | File | Details |
|---|---|---|
| Input | `data/msp-kh-dev.json` | from step 18 |
| Input | `data/OGC_records.json` | whole SoilWise catalogue, written by step 17 |
| Output | `data/msp_type_mismatches.csv` | columns `identifier, title, msp_type, ogc_type, match_method` |

There are no database operations.
```bash
python Augmentation/Resource_Types/compare_msp_vs_ogc_types.py
```

---

## `update_resource_types_from_ogc.py` (step 21)

**Purpose:** for mismatches where the DOI registries confirm the **OGC** type is correct, sets that type in `validate.records`. Matching is strictly 1-to-1 on `identifier`. It prints the type distribution before and after.

| Direction | Table / file | Operation | Details |
|---|---|---|---|
| Input | `data/msp_type_mismatches_with_correct_type.csv` (`--csv`) | read file | produced by step 20 (notebook 05) |
| Input | `<schema>.records` | SELECT | existence check, counts, type distribution |
| Backup | `<schema>.records_backup_<ts>` | CREATE TABLE AS SELECT * | with `--execute`, unless `--no-backup` |
| Output | `<schema>.records` | UPDATE | `SET resource_type, updated_at WHERE identifier = …` |

```bash
python Augmentation/Resource_Types/update_resource_types_from_ogc.py              # dry run
python Augmentation/Resource_Types/update_resource_types_from_ogc.py --execute
```
Flags: `--schema` (default `validate`), `--dbname` (default `.env`).

---

## `resolve_neither_and_unresolved.py` (step 22)

**Purpose:** decides the type for the leftover records with rules:
- **"neither"**: the registry type matched neither MSP nor OGC. Registry types are mapped (`JournalArticle` → Journal Article, `posted-content` → Preprint, …), and Zenodo `Text` is mapped by genre.
- **"unresolved"**: no DOI. EU portal `downloadPublic` URLs become `Report`, project deliverables become `Report`, and curated OGC types are accepted over a generic `Dataset`.

| Direction | Table / file | Operation | Details |
|---|---|---|---|
| Input | `--input-csv` (default `data/msp_type_mismatches_with_correct_type.csv`) | read file | |
| Input | `<schema>.records` | SELECT | `id, identifier, title, resource_type, url, updated_at` |
| Backup | `<schema>.records_backup_<ts>` | CREATE TABLE AS SELECT * | with `--execute`, unless `--no-backup` |
| Output | `<schema>.records` | UPDATE | `SET resource_type, updated_at = NOW() WHERE identifier = …` |
| Output | `--output-csv` (default `data/msp_type_mismatches_fully_resolved.csv`) | write file | the decisions made |

```bash
python Augmentation/Resource_Types/resolve_neither_and_unresolved.py                  # dry run
python Augmentation/Resource_Types/resolve_neither_and_unresolved.py --execute
python Augmentation/Resource_Types/resolve_neither_and_unresolved.py --identifier 10.5281/zenodo.123   # explain one record
```
Both step 21 and step 22 used to default `--dbname` to `msp-kh-dev`; they now use `.env`.
