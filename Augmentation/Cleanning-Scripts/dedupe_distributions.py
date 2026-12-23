#!/usr/bin/env python3
"""
dedupe_distributions.py
--------------------------------------------------------------------------------
Removes duplicate rows from validate.distributions (one-off cleanup, not a pipeline step).

A row is a duplicate when the same record already has a row with the same access_url,
name and format. The oldest row of each group is kept (created_at, then id). Rows that
share a URL but differ in name or format (e.g. "TIFF" and "WWW:URL" for one link) are
kept: they are different descriptions of the link.

Where the duplicates came from: steps 10-12 inserted every link again on each rerun, and
step 11 inserted a record's links once per harvest item. Those inserts now skip links a
record already has (common/distributions.py), so this only needs to run once per database.

Safety
  - Dry run by default: counts only, nothing is written.
  - --apply writes every row it deletes to data/distributions_dedup_backup_<ts>.csv first
    (undo: --restore <csv> --apply), deletes in one transaction, then checks that no
    (record, url, name, format) group lost its last row and no duplicates are left.
  - No table is created, so the migration (step 46) has nothing extra to copy.

Usage
  python Augmentation/Cleanning-Scripts/dedupe_distributions.py            # dry run
  python Augmentation/Cleanning-Scripts/dedupe_distributions.py --apply
  python Augmentation/Cleanning-Scripts/dedupe_distributions.py --restore data/distributions_dedup_backup_<ts>.csv --apply
--------------------------------------------------------------------------------
"""
# --- Clean_MissionSoil-Data bootstrap: repo root on sys.path, .env loaded by common.db ---
import sys as _sys, pathlib as _pl
_ROOT = next(p for p in _pl.Path(__file__).resolve().parents if (p / "common" / "db.py").is_file())
if str(_ROOT) not in _sys.path:
    _sys.path.insert(0, str(_ROOT))
from common.db import DATA_DIR, get_connection, db_config  # noqa: E402  (loads .env)
# --------------------------------------------------------------------------------------------
import argparse
import csv
from datetime import datetime
from pathlib import Path

from psycopg2.extras import execute_values

COLUMNS = ["id", "record_id", "name", "format", "access_url", "description", "created_at", "updated_at"]

# Every row except the oldest of its (record, url, name, format) group.
DUPLICATES_SQL = """
    SELECT id FROM (
        SELECT id, row_number() OVER (
                   PARTITION BY record_id, access_url, name, format
                   ORDER BY created_at, id) AS n
        FROM validate.distributions) t
    WHERE n > 1
"""

COUNTS_SQL = """
    SELECT count(*),
           count(DISTINCT (record_id, access_url, name, coalesce(format, '<null>'))),
           count(DISTINCT (record_id, access_url))
    FROM validate.distributions
"""


def counts(cur):
    cur.execute(COUNTS_SQL)
    rows, groups, links = cur.fetchone()
    return {"rows": rows, "groups": groups, "links": links}


def dedupe(conn, apply: bool, backup_dir: Path = DATA_DIR) -> dict:
    cur = conn.cursor()
    before = counts(cur)
    cur.execute(f"CREATE TEMP TABLE dup_ids ON COMMIT DROP AS {DUPLICATES_SQL}")
    cur.execute("SELECT count(*) FROM dup_ids")
    n_dup = cur.fetchone()[0]
    print(f"validate.distributions: {before['rows']:,} rows, {before['groups']:,} distinct "
          f"(record, url, name, format), {before['links']:,} distinct (record, url)")
    print(f"duplicates to delete: {n_dup:,}  ->  {before['rows'] - n_dup:,} rows left")
    result = {"before": before, "duplicates": n_dup}

    if not apply or n_dup == 0:
        conn.rollback()
        print("dry run: nothing written (use --apply)" if not apply else "nothing to do")
        return result

    backup = backup_dir / f"distributions_dedup_backup_{datetime.now():%Y%m%d_%H%M%S}.csv"
    backup.parent.mkdir(parents=True, exist_ok=True)
    cur.execute(f"SELECT {', '.join('d.' + c for c in COLUMNS)} FROM validate.distributions d "
                f"JOIN dup_ids USING (id) ORDER BY d.record_id, d.created_at")
    with open(backup, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(COLUMNS)
        w.writerows(cur.fetchall())
    print(f"backup of the rows to delete: {backup}")

    cur.execute("DELETE FROM validate.distributions d USING dup_ids WHERE d.id = dup_ids.id")
    deleted = cur.rowcount
    after = counts(cur)
    ok = (deleted == n_dup and after["rows"] == before["rows"] - n_dup
          and after["groups"] == before["groups"] and after["links"] == before["links"]
          and after["rows"] == after["groups"])
    if not ok:
        conn.rollback()
        raise SystemExit(f"check failed, rolled back: deleted {deleted}, before {before}, after {after}")
    conn.commit()
    print(f"COMMITTED: deleted {deleted:,}; now {after['rows']:,} rows, no duplicates left; "
          f"every (record, url, name, format) kept one row")
    print(f"undo: python {Path(__file__).relative_to(_ROOT)} --restore {backup} --apply")
    result.update(deleted=deleted, after=after, backup=str(backup))
    return result


def restore(conn, path: Path, apply: bool) -> int:
    with open(path, newline="", encoding="utf-8") as f:
        rows = [tuple(None if v == "" else v for v in r) for r in csv.reader(f)][1:]
    print(f"{len(rows):,} rows in {path}")
    if not apply:
        print("dry run: nothing written (use --apply)")
        return 0
    cur = conn.cursor()
    execute_values(cur, f"INSERT INTO validate.distributions ({', '.join(COLUMNS)}) VALUES %s "
                        f"ON CONFLICT (id) DO NOTHING", rows, page_size=1000)
    n = cur.rowcount
    conn.commit()
    print(f"COMMITTED: restored {n:,} rows")
    return n


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--apply", action="store_true", help="delete the duplicates (default: dry run)")
    ap.add_argument("--restore", type=Path, help="put back the rows of a backup CSV written by --apply")
    args = ap.parse_args()
    cfg = db_config()
    print(f"Database: {cfg['dbname']} @ {cfg['host']}")
    conn = get_connection()
    try:
        if args.restore:
            restore(conn, args.restore, args.apply)
        else:
            dedupe(conn, args.apply)
    finally:
        conn.close()


if __name__ == "__main__":
    main()
