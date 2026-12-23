# LandClass: land cover and land use per record (pipeline step 45)

For every record in `validate.records`, which LUCAS **land cover** classes (A Artificial land … H Wetlands, 99 classes on 3 levels) and **land use** classes (U1 Primary sector … U4 Unused, 52 classes) the study is about. The labels go to `validate.record_landcover` and `validate.record_landuse`, so the migration (step 46) copies them into `metadata` like every other table.

Copied from `K2X/landcover-landuse-classifier` (the original was only read): the Mistral cascade classifier, its prompts and its label hints. Left out: the Streamlit UI, the run folders, the packing tool. Run `20261014-144936` of that repo (25,129 records, `mistral-small-latest`, about $10) produced the labels that were in `metadata` before this step existed.

**Why this step exists (2026-12-18):** no pipeline step produced land cover or land use. `validate` had none, and `metadata` only kept the October run, carried from one rebuild to the next by steps 46/47 (then 43/44): 12,204 of 39,008 records on dev. Records harvested after October never got a label.

| File | What |
|---|---|
| `classify_land.py` | the step: dry run by default, `--commit` to write |
| `land_engine.py` | Mistral API calls: land use gate, level 1 → 2 → 3 cascade, rate limiter, retries |
| `land_taxonomy.py` | the two class trees, the task instructions, thresholds, the cache fingerprint |
| `land_labels.py` | probabilities → label row; the score cache |
| `label_hints.csv` | per class: taxonomy, code, level, parent, name, the hint the model sees, enabled (Bx0/Bx1/Bx2 are photo-interpretation only and disabled). Also the source of `validate.*_types` |

## What the step does

For each taxonomy, each record gets its labels from the first source that has them:

1. **Already in `validate.record_<taxonomy>`**: kept, never changed.
2. **Carry-over** from `metadata.record_<taxonomy>` (`--source`), matched by identifier like step 47: same id, exact identifier, or DOI-normalised identifier (`https://doi.org/` prefix, case, trailing `.,;`) when that hits exactly one record. Keeps the labels people already see, including the Claude-checked `hiku-run-20261015` rows.
3. **Score cache** `data/landclass/<taxonomy>_<fingerprint>.csv`: the probabilities the model returned earlier for the same identifier.
4. **Mistral** for the records none of the above covers and that have a title or abstract. Scores go to the cache first, then the labels to the table.

A record whose scores select no class gets no row. Its scores are cached, so it is not sent again.

**Labels from scores** (`land_labels.labels_from_scores`): a class is selected when its probability is ≥ 0.60 (level 1) or ≥ 0.50 (levels 2 and 3) **and** its parent is selected. `codes` holds the deepest selected classes, `probabilities` holds them as `code=0.90`, and `l1_codes` / `l2_codes` / `l3_codes` hold every selected class per level. Land use first asks a yes/no gate ("does this record concern land that is actually used …"). A record below 0.50 gets no land use label.

**The cache fingerprint** covers the model, the explore threshold (0.50), the depth (3), the gate and every class name, hint and enabled flag. Change any of them and every record is classified again (and paid for again). The current settings give the fingerprints of run 20261014-144936 (`landcover_ccdf4718552b`, `landuse_91c1defb5a76`); `tests/unit/test_landclass.py` (LC6) fails if that changes by accident. The cache is keyed by the normalised identifier, not the record id, so it survives a rebuild. A record whose title or abstract changed keeps its cached scores. To classify it again, remove its lines from the cache file.

| Direction | Schema / table / file | Operation | Details |
|---|---|---|---|
| Input | `validate.records` | SELECT | `id, identifier, title, abstract` |
| Input | `metadata.records`, `metadata.record_landcover`, `metadata.record_landuse` | SELECT | carry-over; skipped when missing |
| Input / output | `data/landclass/<taxonomy>_<fingerprint>.csv` | read; append (`--commit`) | `key, level, code, parent, prob, run_id`; git-ignored |
| External | Mistral API (`api.mistral.ai`) | POST (`--commit`) | title + abstract (cut at 20,000 characters), 5 records per call |
| Output | `validate.landcover_types`, `validate.landuse_types` | CREATE IF NOT EXISTS, UPSERT | code, level, parent_code, name; descriptions are kept |
| Output | `validate.record_landcover`, `validate.record_landuse` | CREATE IF NOT EXISTS, INSERT … ON CONFLICT DO NOTHING | one row per record; existing rows are never changed |

Commits: types + carry-over + cached labels together, then one commit per batch of 120 classified records. An interrupted run loses nothing: run it again and it continues from the cache.

## Run

```bash
python Augmentation/LandClass/classify_land.py                       # dry run: SELECTs only, no API call, prints counts and a cost estimate
python Augmentation/LandClass/classify_land.py --commit --limit 50   # trial: classify at most 50 records
python Augmentation/LandClass/classify_land.py --commit              # write everything (long: about 0.43 records/s)
python Augmentation/LandClass/classify_land.py --commit --no-classify   # types, carry-over and cache only; no API
python Pipeline/run_pipeline.py --run --live --only 45 --limit 50    # the same trial through the runner
```

**Labels from another database:** `--source-db N` reads the carry-over through `DB_HOSTN`, `DB_NAMEN`, … from `.env`, in a read-only session (`--source` names the schema there). Used on 2026-12-18 to fill dev from stage, where `DB_*2` is `msp-kh-stage`:

```bash
python Augmentation/LandClass/classify_land.py --commit --no-classify --source-db 2 --source validate
```

Result on dev: both type lists (99/52, identical to stage), 12,204 `record_landcover` and 11,589 `record_landuse` rows, each identical to the stage row of the same identifier. 2,611 / 2,806 stage rows matched no dev record (about 2,230 of these records are not in dev; 378 are in dev under a new identifier with the same title, not matched on purpose), and 23 / 20 were ambiguous.

Needs `MISTRAL_API_KEY` in `.env` (see `.env.template`). Without it, `--commit` still writes the types, carry-over and cached labels, then exits 1 and names the records it could not classify.

**Once, before the first live run:** seed the cache from the October run, so the about 13,000 records it scored without finding a label are not sent (and paid for) again. This reads files only and writes the cache:

```bash
python Augmentation/LandClass/classify_land.py --seed-run ~/K2X/landcover-landuse-classifier/runs/20261014-144936
```

It maps the run's record ids to identifiers through `output/20261014-144936/*_results.csv` (or `--seed-ids`). It tolerates the column-aligned `scores_landuse.csv` in that folder, and keeps one record per identifier key. It reports whether the run's fingerprint matches the current settings.

**Dry run on dev, 2026-12-18 (after seeding a scratch cache):** 39,008 records. Land cover: 12,204 carried over, 47 labelled from the cache (7,803 cached records in all), 19,001 to classify. Land use: 11,589 / 51 (of 8,418) / 19,001. Estimate: about $7.70 and 12 h.

**Checked against the October run:** labels recomputed from the seeded cache equal the `metadata` rows of run 20261014-144936 for 11,717 of 11,785 land cover and 11,268 of 11,353 land use records. The rest are records that run scored twice (it was resumed). The DB has the first answer; the cache has the last. Those records keep their DB labels, because carry-over comes before the cache. Against the classifier's own land cover export, all 25,120 identifiers match.

## Not done here

- No re-classification of records that already have a label (e.g. after their abstract was filled by step 39). Delete their rows (and cache lines) to classify them again.
- `description` in the type lists stays empty, as in `metadata`.
- The classifier repo's Streamlit UI for tuning hints and thresholds was not copied. Tune there, copy `label_hints.csv` back, and expect a new fingerprint.
