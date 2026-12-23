#!/usr/bin/env python3
"""
classify_land.py  (pipeline step 45, stage "landclass")
--------------------------------------------------------------------------------
Fills validate.landcover_types, landuse_types, record_landcover and record_landuse,
so step 46 (migration) copies land cover / land use into `metadata` like any other table.

For each taxonomy (land cover: LUCAS A-H; land use: U1-U4), every record in
validate.records gets its labels from the first source that has them:
  1. a row already in validate.record_<taxonomy>: kept, never changed;
  2. carry-over: the record's row in <source>.record_<taxonomy> (default `metadata`),
     matched by identifier like step 47 (same id, exact, or DOI-normalised, one hit only);
  3. the score cache data/landclass/<taxonomy>_<fingerprint>.csv: probabilities the
     model returned earlier for the same identifier and the same settings;
  4. Mistral (land_engine.py): records with a title or abstract that none of the above
     covers. Their scores go to the cache first, then their labels to the table.
A record whose scores give no label gets no row (and is not sent again: its scores are cached).

Dry run by default: only SELECTs; prints what each source would add and what the Mistral
part would cost. Nothing is written and no API is called. --commit writes; it commits the
type lists, carry-over and cached labels first, then one commit per batch of 120 classified
records, so an interrupted run loses nothing (run it again to continue).

    python Augmentation/LandClass/classify_land.py                    # dry run
    python Augmentation/LandClass/classify_land.py --commit           # write, classify the rest
    python Augmentation/LandClass/classify_land.py --commit --limit 50   # classify at most 50 records
    python Augmentation/LandClass/classify_land.py --commit --no-classify  # no API calls
    # labels from another database (read-only), e.g. stage = DB_*2 in .env:
    python Augmentation/LandClass/classify_land.py --commit --no-classify --source-db 2 --source validate
    # once: reuse the scores of an earlier run of K2X/landcover-landuse-classifier (no DB, no API)
    python Augmentation/LandClass/classify_land.py --seed-run ~/K2X/landcover-landuse-classifier/runs/20261014-144936

Needs MISTRAL_API_KEY in .env to classify (see .env.template). Origin:
K2X/landcover-landuse-classifier, run 20261014-144936 (mistral-small-latest).
--------------------------------------------------------------------------------
"""
# --- Clean_MissionSoil-Data bootstrap: repo root on sys.path, .env loaded by common.db ---
import sys as _sys, pathlib as _pl
_ROOT = next(p for p in _pl.Path(__file__).resolve().parents if (p / "common" / "db.py").is_file())
if str(_ROOT) not in _sys.path:
    _sys.path.insert(0, str(_ROOT))
_HERE = _pl.Path(__file__).resolve().parent
if str(_HERE) not in _sys.path:
    _sys.path.insert(0, str(_HERE))
from common.db import DATA_DIR, get_connection  # noqa: E402  (loads .env)
# --------------------------------------------------------------------------------------------
import argparse
import csv
import json
import time
from collections import Counter
from datetime import datetime
from pathlib import Path

from psycopg2.extras import execute_values

import land_engine
from common.record_keys import build_id_map
from land_labels import ScoreCache, labels_from_scores, record_key
from land_taxonomy import (EXPLORE_THRESHOLD, GATE_THRESHOLD, MAX_LEVEL, TAXONOMIES, THRESHOLDS,
                           build_taxonomy, fingerprint, gate_key, load_hints, type_rows)

TAXES = tuple(TAXONOMIES)                     # ("landcover", "landuse")
CACHE_DIR = DATA_DIR / "landclass"
BATCH = 120                                   # records classified, cached and committed together
# Run 20261014-144936: 25,129 records, $10.13, 0.43 records/s (both taxonomies). Used for the estimate only.
USD_PER_RECORD = 10.132 / 25129
SECONDS_PER_RECORD = 1 / 0.43
LAND_COLUMNS = ["record_id", "codes", "probabilities", "l1_codes", "l2_codes", "l3_codes",
                "n_labels", "run_id", "classified_at"]


def q(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


# ---------------------------------------------------------------------------------- database
def table_exists(cur, schema: str, table: str) -> bool:
    cur.execute("SELECT 1 FROM information_schema.tables WHERE table_schema = %s AND table_name = %s",
                (schema, table))
    return cur.fetchone() is not None


def ensure_tables(cur, schema: str) -> None:
    """Same DDL as Migration/validate_schema.sql, for a schema made before these tables existed."""
    s = q(schema)
    for key in TAXES:
        cur.execute(f"""CREATE TABLE IF NOT EXISTS {s}.{key}_types (
            code text PRIMARY KEY, level smallint NOT NULL CHECK (level BETWEEN 1 AND 3),
            parent_code text REFERENCES {s}.{key}_types (code), name text NOT NULL, description text)""")
        cur.execute(f"""CREATE TABLE IF NOT EXISTS {s}.record_{key} (
            record_id uuid PRIMARY KEY REFERENCES {s}.records (id) ON DELETE CASCADE,
            codes text[] NOT NULL, probabilities text[] NOT NULL,
            l1_codes text[] NOT NULL DEFAULT '{{}}', l2_codes text[] NOT NULL DEFAULT '{{}}',
            l3_codes text[] NOT NULL DEFAULT '{{}}', n_labels smallint NOT NULL, run_id text NOT NULL,
            classified_at timestamptz NOT NULL DEFAULT now())""")


def load_types(cur, schema: str, hints: list[dict]) -> dict[str, int]:
    """Upsert every class; parents first (parent_code references code). Descriptions are kept."""
    counts = {}
    for key in TAXES:
        rows = type_rows(key, hints)
        execute_values(cur, f"""INSERT INTO {q(schema)}.{key}_types (code, level, parent_code, name) VALUES %s
            ON CONFLICT (code) DO UPDATE SET level = EXCLUDED.level, parent_code = EXCLUDED.parent_code,
                name = EXCLUDED.name""", rows, page_size=1000)
        counts[key] = len(rows)
    return counts


def read_records(cur, schema: str) -> list[tuple]:
    """[(id, identifier, title, abstract)] in identifier order."""
    cur.execute(f"""SELECT id::text, identifier, coalesce(title, ''), coalesce(abstract, '')
                    FROM {q(schema)}.records ORDER BY identifier, id""")
    return cur.fetchall()


def labelled_ids(cur, schema: str, key: str) -> set[str]:
    if not table_exists(cur, schema, f"record_{key}"):
        return set()
    cur.execute(f"SELECT record_id::text FROM {q(schema)}.record_{key}")
    return {r[0] for r in cur.fetchall()}


def carry_rows(cur, source: str, key: str, records: list[tuple]) -> tuple[dict, Counter]:
    """{new record id: row} from <source>.record_<key>, matched by identifier; plus a Counter
    of how the source rows matched (same id / exact / normalized / ambiguous / no match)."""
    table = f"record_{key}"
    if not (table_exists(cur, source, "records") and table_exists(cur, source, table)):
        return {}, Counter()
    cur.execute(f"""SELECT r.id::text, r.identifier FROM {q(source)}.records r
                    WHERE r.identifier IS NOT NULL
                      AND EXISTS (SELECT 1 FROM {q(source)}.{table} t WHERE t.record_id = r.id)""")
    id_map = build_id_map(cur.fetchall(), [(r[0], r[1]) for r in records if r[1]])
    cur.execute(f"""SELECT record_id::text, codes, probabilities, l1_codes, l2_codes, l3_codes,
                           n_labels, run_id, classified_at FROM {q(source)}.{table}""")
    rank = {"same id": 0, "exact": 1, "normalized": 2}
    best: dict[str, tuple] = {}
    hows = Counter()
    for row in cur.fetchall():
        new_id, how = id_map.get(row[0], (None, "no identifier"))
        hows[how] += 1
        if new_id is None:
            continue
        rec = (new_id, list(row[1]), [str(p) for p in row[2]], list(row[3] or []), list(row[4] or []),
               list(row[5] or []), row[6], row[7], row[8])
        order = (rank[how], -(row[8].timestamp() if row[8] else 0))   # better match, then newest
        if new_id not in best or order < best[new_id][0]:
            best[new_id] = (order, rec)
    return {k: v[1] for k, v in best.items()}, hows


def source_connection(suffix: str):
    """Read-only connection to the database of DB_HOST<suffix>, DB_NAME<suffix>, ... (from .env)."""
    import os
    import psycopg2
    env = {k: os.environ.get(f"DB_{k}{suffix}") for k in ("HOST", "PORT", "NAME", "USER", "PASSWORD")}
    missing = [f"DB_{k}{suffix}" for k in ("HOST", "NAME", "USER") if not env[k]]
    if missing:
        raise SystemExit(f"--source-db {suffix}: missing in .env: {', '.join(missing)}")
    conn = psycopg2.connect(host=env["HOST"], port=int(env["PORT"] or 5432), dbname=env["NAME"], user=env["USER"],
                            password=env["PASSWORD"], options="-c default_transaction_read_only=on")
    conn.set_session(readonly=True)
    return conn


def insert_rows(cur, schema: str, key: str, rows: list[tuple]) -> int:
    """rows as LAND_COLUMNS (classified_at None = now()). Existing rows are never changed."""
    if not rows:
        return 0
    res = execute_values(cur, f"""INSERT INTO {q(schema)}.record_{key} ({', '.join(LAND_COLUMNS)}) VALUES %s
        ON CONFLICT (record_id) DO NOTHING RETURNING 1""", rows,
        template="(%s::uuid, %s::text[], %s::text[], %s::text[], %s::text[], %s::text[], %s, %s, "
                 "coalesce(%s::timestamptz, now()))", page_size=1000, fetch=True)
    return len(res)


def label_row(record_id: str, scores, run_id: str) -> tuple | None:
    lab = labels_from_scores(scores, THRESHOLDS)
    if lab is None:
        return None
    return (record_id, lab["codes"], lab["probabilities"], lab["l1_codes"], lab["l2_codes"],
            lab["l3_codes"], lab["n_labels"], run_id, None)


# ---------------------------------------------------------------------------------- seeding
def seed_from_run(run_dir: Path, ids_csv: Path | None, cache_dir: Path) -> int:
    """Copy the scores of a K2X/landcover-landuse-classifier run into the score cache.
    The run's record ids are mapped to identifiers through its exported results CSV."""
    cfg = json.loads((run_dir / "run.json").read_text())
    run_id = cfg["run_id"]
    hints = load_hints(run_dir / "label_hints.csv")
    current = load_hints()
    model = land_engine.model_name()
    done_file = run_dir / "done_ids.txt"
    done = set(done_file.read_text().split()) if done_file.exists() else set()
    csvs = [ids_csv] if ids_csv else sorted((run_dir.parent.parent / "output" / run_id).glob("*_results.csv"))
    ident = {}
    for path in csvs:
        with open(path, newline="", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                ident.setdefault(r["id"], r["identifier"])
    if not ident:
        raise SystemExit(f"No id -> identifier map: give --seed-ids (looked for {csvs or 'output/<run_id>/*_results.csv'})")
    print(f"Seeding the score cache from run {run_id} ({len(done):,} records done, {len(ident):,} identifiers)")
    for key in cfg["taxonomies"]:
        gate = cfg.get("gate")
        fp = fingerprint(key, hints, cfg.get("model", ""), cfg["explore_threshold"], cfg.get("max_level", 3),
                         gate_key(key, gate) if gate is not None else None)
        now = fingerprint(key, current, model, EXPLORE_THRESHOLD, MAX_LEVEL, gate_key(key, GATE_THRESHOLD))
        cache = ScoreCache(cache_dir, key, fp)
        rows, owner = [], {}            # owner: key -> the first record id seen with it (no mixing of two records)
        with open(run_dir / f"scores_{key}.csv", newline="", encoding="utf-8") as f:
            for raw in csv.DictReader(f):
                r = {k.strip(): (v or "").strip() for k, v in raw.items()}   # tolerate column-aligned files
                if r["id"] in done and r["id"] in ident:
                    rk = record_key(r["id"], ident[r["id"]])
                    if owner.setdefault(rk, r["id"]) == r["id"]:
                        rows.append((rk, r["level"], r["code"], r["parent"], r["prob"]))
        added = cache.add(rows, run_id)
        print(f"  {key:<10} fingerprint {fp}: {added:,} identifiers added ({len(cache):,} in {cache.path.name}); "
              + ("matches the current settings" if fp == now else f"current settings have {now}: NOT used by step 45"))
    return 0


# ---------------------------------------------------------------------------------- main
def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--commit", action="store_true", help="Write (default: dry run, SELECTs only, no API call)")
    ap.add_argument("--limit", type=int, default=0, help="Classify at most N records with Mistral")
    ap.add_argument("--no-classify", action="store_true", help="Only types, carry-over and cached scores")
    ap.add_argument("--schema", default="validate", help="Schema to fill (default validate)")
    ap.add_argument("--source", default="metadata", help="Schema to carry labels over from (default metadata)")
    ap.add_argument("--source-db", metavar="N",
                    help="Read the carry-over from the database of DB_HOSTN, DB_NAMEN, ... in .env (e.g. 2), "
                         "in a read-only session, instead of the working database")
    ap.add_argument("--cache-dir", type=Path, default=CACHE_DIR, help=f"Score cache folder (default {CACHE_DIR})")
    ap.add_argument("--seed-run", type=Path, help="Add an earlier classifier run's scores to the cache, then stop")
    ap.add_argument("--seed-ids", type=Path, help="CSV with id,identifier for --seed-run (default: the run's results CSVs)")
    a = ap.parse_args()

    if a.seed_run:
        return seed_from_run(a.seed_run, a.seed_ids, a.cache_dir)

    hints = load_hints()
    model = land_engine.model_name()
    taxes = {k: build_taxonomy(k, hints) for k in TAXES}
    gates = {k: (TAXONOMIES[k]["gate"], GATE_THRESHOLD) for k in TAXES if TAXONOMIES[k].get("gate")}
    caches = {k: ScoreCache(a.cache_dir, k, fingerprint(k, hints, model, EXPLORE_THRESHOLD, MAX_LEVEL,
                                                        gate_key(k, GATE_THRESHOLD))) for k in TAXES}

    conn = get_connection()
    conn.autocommit = False
    cur = conn.cursor()
    src_conn = source_connection(a.source_db) if a.source_db else None
    src_cur = src_conn.cursor() if src_conn else cur
    try:
        print("=" * 84)
        print(f"  LAND COVER / LAND USE -> {a.schema}   [{'COMMIT' if a.commit else 'DRY RUN: SELECTs only, no API call'}]")
        print("=" * 84)
        records = read_records(cur, a.schema)
        rec_by_id = {r[0]: r for r in records}
        keys = {r[0]: record_key(r[0], r[1]) for r in records}
        no_text = {r[0] for r in records if not (r[2].strip() or r[3].strip())}
        print(f"{a.schema}.records: {len(records):,} ({len(no_text):,} without title and abstract: never classified)")
        src_name = f"{src_conn.info.dbname}.{a.source}" if src_conn else a.source
        print(f"Model {model}; carry-over from '{src_name}'; cache {a.cache_dir}")

        plan = {}
        for k in TAXES:
            present = labelled_ids(cur, a.schema, k)
            carry, hows = carry_rows(src_cur, a.source, k, records)
            carry = {i: r for i, r in carry.items() if i not in present}
            left = [r[0] for r in records if r[0] not in present and r[0] not in carry]
            cached = [i for i in left if keys[i] in caches[k]]
            cached_rows = [row for row in (label_row(i, caches[k].get(keys[i]), caches[k].run_ids[keys[i]])
                                           for i in cached) if row]
            todo = [i for i in left if keys[i] not in caches[k] and i not in no_text]
            plan[k] = dict(carry=carry, cached_rows=cached_rows, todo=todo)
            src = ", ".join(f"{h} {n:,}" for h, n in hows.most_common()) or f"no {src_name}.record_{k}"
            print(f"\n[{k}] {caches[k].path.name}: {len(caches[k]):,} identifiers")
            print(f"  already in {a.schema:<10} {len(present):>8,}")
            print(f"  carry-over            {len(carry):>8,}   ({src_name} rows matched: {src})")
            print(f"  from the score cache  {len(cached_rows):>8,}   labelled, of {len(cached):,} cached records")
            print(f"  to classify           {len(todo):>8,}")

        todo_all = list(dict.fromkeys(i for k in TAXES for i in plan[k]["todo"]))
        if a.limit:
            todo_all = todo_all[:a.limit]
        send = len({keys[i] for i in todo_all})
        print(f"\nMistral: {send:,} records to send"
              + (f" (--limit {a.limit})" if a.limit else "")
              + f", about ${send * USD_PER_RECORD:,.2f} and {send * SECONDS_PER_RECORD / 3600:,.1f} h "
              "at the speed of run 20261014-144936")

        if not a.commit:
            conn.rollback()
            print("DRY RUN finished: nothing written, no API called. Use --commit to apply.")
            return 0

        # 1. types, carry-over, cached labels: one commit
        ensure_tables(cur, a.schema)
        types = load_types(cur, a.schema, hints)
        print("\nTypes upserted: " + ", ".join(f"{k}_types {n}" for k, n in types.items()))
        for k in TAXES:
            n_carry = insert_rows(cur, a.schema, k, list(plan[k]["carry"].values()))
            n_cache = insert_rows(cur, a.schema, k, plan[k]["cached_rows"])
            print(f"  record_{k:<10} carried over {n_carry:,}, from the cache {n_cache:,}")
        conn.commit()

        # 2. classify the rest with Mistral
        if not todo_all or a.no_classify:
            if todo_all:
                print(f"--no-classify: {send:,} records stay without a label.")
        else:
            try:
                engine = land_engine.Engine(model=model)
            except land_engine.MistralError as e:
                print(f"[ERROR] {e}\n{send:,} records were not classified. Types, carry-over and cached "
                      "labels are committed. Add the key and run again, or use --no-classify.")
                return 1
            run_id = datetime.now().strftime("%Y%m%d-%H%M%S")
            todo_sets = {k: set(plan[k]["todo"]) for k in TAXES}
            print(f"\n{engine.describe()}; run {run_id}")
            t0, done = time.time(), 0
            for start in range(0, len(todo_all), BATCH):
                batch = todo_all[start:start + BATCH]
                for k in TAXES:
                    mine = [i for i in batch if i in todo_sets[k]]
                    first = {}                          # one record per identifier key goes to the API
                    for i in mine:
                        if keys[i] not in caches[k]:
                            first.setdefault(keys[i], i)
                    if first:
                        recs = [{"id": i, "title": rec_by_id[i][2], "abstract": rec_by_id[i][3]} for i in first.values()]
                        scores = engine.classify(taxes[k], recs, EXPLORE_THRESHOLD, MAX_LEVEL, gates.get(k))
                        caches[k].add([(keys[s.record_id], s.level, s.code, s.parent, f"{s.prob:.4f}")
                                       for s in scores], run_id)
                    rows = [row for row in (label_row(i, caches[k].get(keys[i]), caches[k].run_ids.get(keys[i], run_id))
                                            for i in mine) if row]
                    insert_rows(cur, a.schema, k, rows)
                conn.commit()
                done += len(batch)
                rate = done / max(time.time() - t0, 1e-6)
                print(f"Progress: {done}/{len(todo_all)}  {rate:.2f} rec/s  ${engine.cost_usd:.3f}  "
                      f"({engine.calls:,} calls)", flush=True)

        for k in TAXES:
            cur.execute(f"SELECT count(*) FROM {q(a.schema)}.record_{k}")
            print(f"{a.schema}.record_{k}: {cur.fetchone()[0]:,} rows of {len(records):,} records")
        conn.commit()
        print("COMMITTED.")
        return 0
    except Exception as exc:
        conn.rollback()
        print(f"\n[ERROR] {type(exc).__name__}: {exc}\nThe current batch was rolled back; "
              "committed batches and cached scores stay. Run again to continue.")
        raise
    finally:
        cur.close()
        conn.close()
        if src_conn:
            src_conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
