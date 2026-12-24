# data

Local input and output files. The folder is git-ignored (this README is the only file meant to be shared). All scripts find it through `common.db.DATA_DIR`.

| File | Written by | Read by |
|---|---|---|
| `eu_cap_practice_abstracts.json` | `Harvesting/EUCAP/harvest_eucap_practice_abstracts.py`; fixed in place by `enrich_eucap_practice_abstracts.py` (backup `.json.bak`) | `Harmonize/insert_eucap_practices.py`; `harvest_eucap_projects.py` (lookup) |
| `eucap_projects.json` | `Harvesting/EUCAP/harvest_eucap_projects.py` (step 3): EU CAP project page → project code | `Harmonize/insert_eucap_practices.py` (step 12) |
| `eufarmbook_projects.json` | nothing (old manual fallback) | `harvest_eucap_practice_abstracts.py`, only if the DB is unreachable |
| `OGC_records.json` | `Augmentation/Resource_Types/fetch_soilwise_records.py` (step 17) | `compare_msp_vs_ogc_types.py` (step 19) |
| `msp-kh-dev.json` | `fetch_msp_kh_records.py` | `compare_msp_vs_ogc_types.py` |
| `msp_type_mismatches.csv` | `compare_msp_vs_ogc_types.py` | notebook 05 (registry check) |
| `msp_type_mismatches_with_correct_type.csv` | notebook 05 (original repo) | `update_resource_types_from_ogc.py`, `resolve_neither_and_unresolved.py` |
| `msp_type_mismatches_fully_resolved.csv` | `resolve_neither_and_unresolved.py` | not read by any script |
| `enrich_abstracts_cache.json` | `Augmentation/Enrichment/enrich_missing_abstracts.py` (step 8): DOIs no registry has an abstract for, with the date checked | the same script, to skip those DOIs for `--recheck-days` (default 30). Safe to delete: the next run looks them up again |
| `doi_completer_cache.json` | `Augmentation/Enrichment/complete_doi_metadata.py` (step 9), also in a dry run: `{key: {checked, fields, sources}}` for every DOI (key = the DOI), OpenAIRE id (`openaire:<id>`) or data.europa.eu dataset (`dataeuropa:<id>`) a source answered, saved every 2,000 DOIs | the same script: answered DOIs are not asked again for `--recheck-days` (default 30), so `--commit` after a dry run only writes. Safe to delete (the next run asks the registries again, about 25 min for dev) |
| `registry_cache.json` | `Augmentation/Resource_Types/resolve_types_from_doi_registries.py`: registry answers | the same script |
| `landclass/<taxonomy>_<fingerprint>.csv` | `Augmentation/LandClass/classify_land.py` (step 45, `--commit`): the Mistral scores per identifier | the same script; deleting it means paying for the classification again |
| `backups/fill_validate_doi_<ts>.json` | `Augmentation/Enrichment/fill_validate_from_doi_completer.py --commit`: the records, links and persons it changed | the same script with `--undo <file>` |
| `backups/` (other files) | made by hand before a write on dev, e.g. `harvest_items_schemaorg_before_step9_<ts>.jsonl.gz` (`hash`, `resultobject`, `doimetadata` of every schema.org item before step 9's first commit, 2026-12-18) | restore by hand if needed |
| `distributions_dedup_backup_<ts>.csv` | `Augmentation/Cleanning-Scripts/dedupe_distributions.py --apply`: the rows it deleted | the same script with `--restore` (undo) |
| `language_recovered.csv` | **nothing in the repo**; supply it | `clean_record_languages.py --recovered-csv` |
| `detected_duplicates_for_review.json` | `Augmentation/Cleanning-Scripts/detect_duplicates.py` (step 15) | `clean_and_deduplicate_kh_dev.py` |
