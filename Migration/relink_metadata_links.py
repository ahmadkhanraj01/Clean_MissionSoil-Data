#!/usr/bin/env python3
"""
relink_metadata_links.py  (pipeline step 44)
--------------------------------------------------------------------------------
Relinks the metadata-only tables to the new record ids after step 43.

Why: a rebuild gives the records new ids. Step 43 carries `record_landcover`, `record_landuse`
and `recommendation_events` over from the old metadata (now `metadata_backup_<ts>`) by id only,
so every row of a record whose id changed is dropped (land tables) or loses its link
(`recommendation_events.record_id` set to NULL).

What it does, in ONE transaction, with the NEWEST `metadata_backup_*` schema (or --backup):
  1. Old record id -> identifier, from the backup's `records`, then its `records_backup_*`
     snapshots (first one found wins for an id).
  2. Old id -> new id in `metadata.records`: same id if it still exists, else the same
     identifier, else the same identifier after normalising (DOI URL prefix, case, trailing
     `.,;`) if that hits exactly ONE new record. Anything else is not linked.
  3. record_landcover / record_landuse: inserts the backup rows whose record is not linked yet
     (one row per new record; the exact match first, then the newest classified_at).
     Rows already present are never changed.
  4. recommendation_events: fills a NULL record_id from the backup row with the same id, and
     adds backup events that are missing from metadata.
  5. Prints per table: linked now, not linkable (no match / ambiguous).

Dry run by default: everything runs and is then ROLLED BACK. Add --commit to keep it.
Running it twice changes nothing the second time.

    python Migration/relink_metadata_links.py            # dry run (rolled back)
    python Migration/relink_metadata_links.py --commit   # apply
--------------------------------------------------------------------------------
"""
# --- Clean_MissionSoil-Data bootstrap: repo root on sys.path, .env loaded by common.db ---
import sys as _sys, pathlib as _pl
_ROOT = next(p for p in _pl.Path(__file__).resolve().parents if (p / "common" / "db.py").is_file())
if str(_ROOT) not in _sys.path:
    _sys.path.insert(0, str(_ROOT))
from common.db import get_connection  # noqa: E402  (loads .env)
# --------------------------------------------------------------------------------------------
import argparse
import re
from collections import Counter, defaultdict

from psycopg2.extras import execute_values

LAND_TABLES = ("record_landcover", "record_landuse")      # one row per record (PRIMARY KEY record_id)
EVENT_TABLES = ("recommendation_events",)                 # own id; record_id nullable

_DOI_PREFIX = re.compile(r"^(https?://)?(dx\.)?doi\.org/", re.I)


def norm_key(identifier: str) -> str:
    """Identifier key that ignores a DOI URL prefix, case and trailing `.,;`."""
    s = _DOI_PREFIX.sub("", identifier.strip())
    return re.sub(r"[.,;]+$", "", s).lower()


def build_id_map(old_rows, new_rows):
    """{old_id: (new_id or None, how)} with how in: same id, exact, normalized, ambiguous, no match.

    old_rows: [(old_id, identifier)] in priority order (the first row of a repeated id wins).
    new_rows: [(new_id, identifier)] of the new records.
    """
    new_ids = {i for i, _ in new_rows}
    exact = defaultdict(set)
    by_key = defaultdict(set)
    for i, ident in new_rows:
        exact[ident].add(i)
        by_key[norm_key(ident)].add(i)
    out = {}
    for old_id, ident in old_rows:
        if old_id in out:
            continue
        if old_id in new_ids:
            out[old_id] = (old_id, "same id")
        elif len(exact.get(ident, ())) == 1:
            out[old_id] = (next(iter(exact[ident])), "exact")
        else:
            hits = by_key.get(norm_key(ident), set())
            out[old_id] = ((next(iter(hits)), "normalized") if len(hits) == 1
                           else (None, "ambiguous") if hits else (None, "no match"))
    return out


# ---------------------------------------------------------------------------------- database
def q(name):
    return '"' + name.replace('"', '""') + '"'


def tables(cur, schema):
    cur.execute("SELECT table_name FROM information_schema.tables WHERE table_schema = %s "
                "AND table_type = 'BASE TABLE'", (schema,))
    return {r[0] for r in cur.fetchall()}


def columns(cur, schema, table):
    cur.execute("SELECT column_name FROM information_schema.columns WHERE table_schema = %s "
                "AND table_name = %s ORDER BY ordinal_position", (schema, table))
    return [r[0] for r in cur.fetchall()]


def newest_backup(cur, target):
    cur.execute("SELECT nspname FROM pg_namespace WHERE nspname LIKE %s ORDER BY nspname DESC LIMIT 1",
                (target.replace("_", r"\_") + r"\_backup\_%",))
    row = cur.fetchone()
    return row[0] if row else None


def old_records(cur, backup):
    """[(id, identifier)] from backup.records, then its records_backup_* snapshots."""
    have = tables(cur, backup)
    names = (["records"] if "records" in have else []) + sorted(t for t in have if t.startswith("records_backup_"))
    rows = []
    for t in names:
        if {"id", "identifier"} <= set(columns(cur, backup, t)):
            cur.execute(f"SELECT id::text, identifier FROM {q(backup)}.{q(t)} WHERE identifier IS NOT NULL")
            rows += cur.fetchall()
    return rows


def relink_land(cur, backup, target, table):
    cols = [c for c in columns(cur, backup, table) if c in set(columns(cur, target, table))]
    sel = ", ".join("m.new_id" if c == "record_id" else f"b.{q(c)}" for c in cols)
    newest = ", b.classified_at DESC" if "classified_at" in cols else ""
    cur.execute(f"""INSERT INTO {q(target)}.{q(table)} ({', '.join(q(c) for c in cols)})
        SELECT DISTINCT ON (m.new_id) {sel}
        FROM {q(backup)}.{q(table)} b JOIN _relink_map m ON m.old_id = b.record_id
        WHERE m.new_id IS NOT NULL
          AND NOT EXISTS (SELECT 1 FROM {q(target)}.{q(table)} t WHERE t.record_id = m.new_id)
        ORDER BY m.new_id, (m.how = 'exact') DESC{newest}
        ON CONFLICT DO NOTHING""")
    return cur.rowcount


def relink_events(cur, backup, target, table):
    cur.execute(f"""UPDATE {q(target)}.{q(table)} e SET record_id = m.new_id
        FROM {q(backup)}.{q(table)} b JOIN _relink_map m ON m.old_id = b.record_id
        WHERE e.id = b.id AND e.record_id IS NULL AND m.new_id IS NOT NULL""")
    updated = cur.rowcount
    cols = [c for c in columns(cur, backup, table) if c in set(columns(cur, target, table))]
    sel = ", ".join("m.new_id" if c == "record_id" else f"b.{q(c)}" for c in cols)
    cur.execute(f"""INSERT INTO {q(target)}.{q(table)} ({', '.join(q(c) for c in cols)})
        SELECT {sel} FROM {q(backup)}.{q(table)} b LEFT JOIN _relink_map m ON m.old_id = b.record_id
        WHERE NOT EXISTS (SELECT 1 FROM {q(target)}.{q(table)} e WHERE e.id = b.id)
        ON CONFLICT DO NOTHING""")
    return updated, cur.rowcount


def unlinked(cur, backup, table):
    """Counter of `how` for backup rows with a record_id that could not be linked."""
    cur.execute(f"""SELECT coalesce(m.how, 'old id unknown'), count(*) FROM {q(backup)}.{q(table)} b
        LEFT JOIN _relink_map m ON m.old_id = b.record_id
        WHERE b.record_id IS NOT NULL AND m.new_id IS NULL GROUP BY 1""")
    return Counter(dict(cur.fetchall()))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--commit", action="store_true", help="Keep the result (default: dry run, rolled back)")
    ap.add_argument("--target", default="metadata")
    ap.add_argument("--backup", help="Backup schema to read (default: the newest <target>_backup_*)")
    a = ap.parse_args()

    conn = get_connection()
    conn.autocommit = False
    cur = conn.cursor()
    try:
        backup = a.backup or newest_backup(cur, a.target)
        cur.execute("SELECT 1 FROM pg_namespace WHERE nspname = %s", (a.target,))
        if not backup or not cur.fetchone():
            print(f"No '{a.target}' or no '{a.target}_backup_*' schema: nothing to relink.")
            return
        print("=" * 84)
        print(f"  RELINK '{a.target}' from '{backup}'   [{'COMMIT' if a.commit else 'DRY RUN, rolled back at the end'}]")
        print("=" * 84)

        cur.execute(f"SELECT id::text, identifier FROM {q(a.target)}.records WHERE identifier IS NOT NULL")
        new_rows = cur.fetchall()
        id_map = build_id_map(old_records(cur, backup), new_rows)
        hows = Counter(how for _, how in id_map.values())
        print(f"Old record ids: {len(id_map):,}  ->  " + ", ".join(f"{k} {v:,}" for k, v in hows.most_common()))

        cur.execute("CREATE TEMP TABLE _relink_map (old_id uuid PRIMARY KEY, new_id uuid, how text) ON COMMIT DROP")
        execute_values(cur, "INSERT INTO _relink_map VALUES %s",
                       [(o, n, h) for o, (n, h) in id_map.items()], page_size=5000)

        both = tables(cur, backup) & tables(cur, a.target)
        for t in LAND_TABLES:
            if t in both:
                n = relink_land(cur, backup, a.target, t)
                miss = unlinked(cur, backup, t)
                print(f"  {t:<24} linked now {n:>8,}   not linkable: "
                      + (", ".join(f"{k} {v:,}" for k, v in sorted(miss.items())) or "none"))
        for t in EVENT_TABLES:
            if t in both:
                upd, ins = relink_events(cur, backup, a.target, t)
                miss = unlinked(cur, backup, t)
                print(f"  {t:<24} record_id filled {upd:>6,}, events added {ins:,}   not linkable: "
                      + (", ".join(f"{k} {v:,}" for k, v in sorted(miss.items())) or "none"))

        if a.commit:
            conn.commit()
            print("COMMITTED.")
        else:
            conn.rollback()
            print("DRY RUN finished: everything was rolled back, nothing changed. Use --commit to apply.")
    except Exception as exc:
        conn.rollback()
        print(f"\n[ERROR] {exc}\nRolled back, nothing changed.")
        raise
    finally:
        cur.close()
        conn.close()


if __name__ == "__main__":
    main()
