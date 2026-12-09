#!/usr/bin/env python3
"""Strip HTML/XML tags and entities from records.title and records.abstract.

Focused alternative to the full messy-metadata pass: it only touches the two
free-text fields that carry JATS/HTML fragments, e.g.

    <b>A hybrid </b><b><i>in situ</i></b> ...
    Climate, CO <sub>2</sub> and human population impacts ...
    <jats:title>Abstract</jats:title><jats:p>Lakes ...</jats:p>
    <scp>CO</scp><sub>2</sub> evasion from boreal lakes ...

What it does (and nothing else -- no emoji/pipe/mojibake rules):
  1. strips JATS section labels (``<jats:title>Abstract</jats:title>``,
     ``<jats:title/>``) so the abstract does not start with "Abstract",
  2. strips raw tags; ``<sub>``/``<sup>`` join the word (``CO<sub>2</sub>`` ->
     ``CO2``), every other tag becomes a space so words do not merge,
  3. decodes HTML/XML entities (repeatedly, so double-escaped markup is caught),
  4. strips tags that the entity decode just revealed,
  5. turns NBSP into a normal space and collapses runs of spaces/tabs.

It scans both copies, exactly like the full cleanup:
  * ``records.title`` / ``records.abstract`` (target ``column``)
  * the same keys inside ``raw_metadata`` (target ``raw_metadata``), never creating
    a key that does not already exist
  * when both copies are identical and dirty, one ``both`` row covers them.

Default is a READ-ONLY dry run. It writes
``<prefix>_before_after.csv`` in the same schema as ``dry_run.py``, so the
existing gate and writer can be used:

    # 1. produce the reviewable diff (read-only)
    python3 Augmentation/Backfill/cleanup/clean_html_text.py

    # 2. gate it
    python3 Augmentation/Backfill/cleanup/verify_diff.py \
        Augmentation/Backfill/output/dryrun/html_cleanup_before_after.csv

    # 3. apply (backup + one transaction + audit)
    python3 Augmentation/Backfill/cleanup/apply_cleanup.py \
        Augmentation/Backfill/output/dryrun/html_cleanup_before_after.csv \
        --apply --expect-records N --expect-rows M

``--apply`` does steps 1-3 in one command (it calls ``apply_cleanup.py`` with
the counts from the scan).

Usage:
    python3 clean_html_text.py                       # dry run, default output prefix
    python3 clean_html_text.py --limit 500           # smoke test
    python3 clean_html_text.py --out-prefix /tmp/html_cleanup
    python3 clean_html_text.py --columns-only        # leave raw_metadata alone
    python3 clean_html_text.py --apply               # generate CSV, then write
"""
from __future__ import annotations

# --- Clean_MissionSoil-Data bootstrap: repo root on sys.path, .env loaded by common.db ---
import sys as _sys, pathlib as _pl
_ROOT = next(p for p in _pl.Path(__file__).resolve().parents if (p / "common" / "db.py").is_file())
if str(_ROOT) not in _sys.path:
    _sys.path.insert(0, str(_ROOT))
from common.db import get_connection, default_schema  # noqa: E402  (loads <repo>/.env)
# validate since 2026-10-07; the queries use unqualified table names, so search_path is pinned
DB_SCHEMA = default_schema()
# ------------------------------------------------------------------------------------------

import argparse
import csv
import os
import subprocess
import sys
from collections import Counter
from pathlib import Path

import psycopg2.extras

sys.path.insert(0, str(Path(__file__).resolve().parent))
from cleanup_rules import clean_html_only, has_html_markup  # noqa: E402

PROJECT_ROOT = Path(__file__).resolve().parents[1]  # Augmentation/Backfill
TEXT_FIELDS = ("title", "abstract")
TARGET_COL = "column"
TARGET_RAW = "raw_metadata"
TARGET_BOTH = "both"

csv.field_size_limit(10**9)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out-prefix", default=str(PROJECT_ROOT / "output" / "dryrun"
                                                / "html_cleanup"),
                    help="output is <prefix>_before_after.csv "
                         "(default: Augmentation/Backfill/output/dryrun/html_cleanup)")
    ap.add_argument("--limit", type=int, default=0,
                    help="only scan the first N records (smoke test)")
    ap.add_argument("--columns-only", action="store_true",
                    help="clean records.title/abstract but not raw_metadata copies")
    ap.add_argument("--force", action="store_true",
                    help="overwrite an existing output CSV")
    ap.add_argument("--apply", action="store_true",
                    help="after writing the CSV, run apply_cleanup.py to write it to the DB")
    ap.add_argument("--env", default=None,
                    help="ignored; DB settings come from <repo>/.env via common/db.py")
    args = ap.parse_args()

    prefix = Path(args.out_prefix)
    csv_path = prefix.with_name(prefix.name + "_before_after.csv")
    if csv_path.exists() and not args.force:
        sys.exit(f"refusing to overwrite: {csv_path}\n"
                 "pick another --out-prefix, or pass --force if you mean it.")
    csv_path.parent.mkdir(parents=True, exist_ok=True)

    conn = get_connection(search_path=DB_SCHEMA)
    cur = conn.cursor(name="html_clean", cursor_factory=psycopg2.extras.RealDictCursor)
    cur.itersize = 2000
    cur.execute("select id, identifier, title, abstract, raw_metadata from records")

    flat_rows = []          # one per (record, target, field)
    by_target: Counter = Counter()
    by_field: Counter = Counter()
    records: set[str] = set()
    n_scanned = 0

    for row in cur:
        n_scanned += 1
        if args.limit and n_scanned > args.limit:
            break

        raw = row.get("raw_metadata") or {}
        if not isinstance(raw, dict):
            raw = {}

        for field in TEXT_FIELDS:
            col_val = row.get(field)
            raw_val = raw.get(field)
            col_new = clean_html_only(col_val) if has_html_markup(col_val) else col_val
            raw_new = (clean_html_only(raw_val)
                       if (not args.columns_only and has_html_markup(raw_val)) else raw_val)

            col_dirty = isinstance(col_val, str) and col_new != col_val
            raw_dirty = isinstance(raw_val, str) and raw_new != raw_val

            def add(target: str, before, after) -> None:
                flat_rows.append({
                    "id": str(row.get("id")),
                    "identifier": row.get("identifier"),
                    "target": target,
                    "field": field,
                    "before": before,
                    "after": after,
                })
                by_target[target] += 1
                by_field[field] += 1
                records.add(str(row.get("id")))

            if col_dirty and raw_dirty and col_val == raw_val:
                add(TARGET_BOTH, col_val, col_new)
            else:
                if col_dirty:
                    add(TARGET_COL, col_val, col_new)
                if raw_dirty:
                    add(TARGET_RAW, raw_val, raw_new)

    cur.close()
    conn.close()

    scanned = min(n_scanned, args.limit) if args.limit else n_scanned
    print(f"db: {os.getenv('DB_HOST')}:{os.getenv('DB_PORT')}/{os.getenv('DB_NAME')}"
          f"  schema: {DB_SCHEMA}")
    print(f"scanned={scanned} changed_records={len(records)} "
          f"field_changes={len(flat_rows)}")
    print("by target:", dict(by_target.most_common()))
    print("by field :", dict(by_field.most_common()))

    with open(csv_path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["id", "identifier", "target", "field",
                                          "before", "after"])
        w.writeheader()
        w.writerows(flat_rows)
    print("written", csv_path)

    if not flat_rows:
        print("nothing to clean.")
        return 0

    if not args.apply:
        print("\nDry run only, nothing written to the DB. Review the CSV, then run:")
        print(f"  python3 {Path(__file__).resolve().relative_to(_ROOT)} "
              f"--out-prefix {prefix} --apply --force")
        print("or apply the existing CSV directly:")
        print(f"  python3 Augmentation/Backfill/cleanup/apply_cleanup.py {csv_path} "
              f"--apply --expect-records {len(records)} --expect-rows {len(flat_rows)}")
        return 0

    apply_script = Path(__file__).resolve().parent / "apply_cleanup.py"
    cmd = [sys.executable, str(apply_script), str(csv_path), "--apply",
           "--expect-records", str(len(records)), "--expect-rows", str(len(flat_rows))]
    print("\nrunning:", " ".join(cmd))
    return subprocess.run(cmd, cwd=_ROOT).returncode


if __name__ == "__main__":
    raise SystemExit(main())
