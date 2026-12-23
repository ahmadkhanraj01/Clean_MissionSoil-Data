#!/usr/bin/env python3
"""
fill_validate_from_doi_completer.py  (one-off, not a pipeline step)
--------------------------------------------------------------------------------
Brings what step 9 (complete_doi_metadata.py) added to harvest.items into an already
harmonized and cleaned `validate`, without re-running the harmonizer; since 2026-12-18 also any
other date a harvest item now has that its record lacks (e.g. EU-FarmBook dates repaired with
`harvest_eufarmbook_contributions.py --fix-dates`).

Why not just rerun steps 10-12: harmonize_all_to_validate.py upserts title, abstract,
resource_type, language, license, url, spatial and raw_metadata of every record with the raw
harvest values, which undoes the cleaning, resource-type and Backfill steps (13-43) and brings
back records the dedup removed. In a full pipeline run that is fine (the later steps follow);
on a database that is already cleaned, use this script instead.

On the validate record with the same identifier (the identifier the harmonizer uses:
`identifier`, else `@id`), with the harmonizer's own rules and date parsing:
  * publication_date       := datePublished, else the `date` column, only where it is NULL
  * resource_creation_date := dateCreated, else that date, only where it is NULL
  * the authors step 9 added (doimetadata set)
                           -> validate.persons (matched case-insensitively by name, like the
                              harmonizer; new names inserted) and validate.record_person
                              (ON CONFLICT DO NOTHING)
Nothing else is touched; the registry publisher stays in harvest.items.doimetadata.

Dry run by default (SELECTs only). --commit writes in one transaction and saves every change to
data/backups/fill_validate_doi_<timestamp>.json; --undo <that file> reverses it.

    python Augmentation/Enrichment/fill_validate_from_doi_completer.py              # dry run
    python Augmentation/Enrichment/fill_validate_from_doi_completer.py --commit
    python Augmentation/Enrichment/fill_validate_from_doi_completer.py --undo data/backups/fill_validate_doi_<ts>.json
--------------------------------------------------------------------------------
"""
# --- Clean_MissionSoil-Data bootstrap: repo root on sys.path, .env loaded by common.db ---
import sys as _sys, pathlib as _pl
_ROOT = next(p for p in _pl.Path(__file__).resolve().parents if (p / "common" / "db.py").is_file())
if str(_ROOT) not in _sys.path:
    _sys.path.insert(0, str(_ROOT))
from common.db import DATA_DIR, get_connection  # noqa: E402  (loads .env)
# --------------------------------------------------------------------------------------------
import argparse
import datetime as dt
import importlib.util
import json
import uuid
from collections import Counter
from pathlib import Path

from psycopg2.extras import execute_values

_spec = importlib.util.spec_from_file_location("harmonize_all", _ROOT / "Harmonize" / "harmonize_all_to_validate.py")
_hz = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_hz)
parse_date = _hz.parse_date          # the harmonizer's own date parsing


def record_identifier(ident: str, obj: dict) -> str:
    """The identifier parse_schema_org gives the record."""
    return str(obj.get("identifier") or obj.get("@id") or ident or "").strip()


def plan(cur):
    """Read everything and work out the changes. Returns (dates, links, new_persons, stats).
    dates: {record_id: (publication date, creation date, set publication_date, set resource_creation_date)}."""
    st = Counter()
    cur.execute("""SELECT identifier, source, resultobject, date, doimetadata FROM harvest.items
                   WHERE resulttype = 'schema.org' ORDER BY source, identifier, hash""")
    completed, harvest_dates = {}, {}
    for ident, src, robj, date_col, meta in cur.fetchall():
        try:
            obj = json.loads(robj) if isinstance(robj, str) else (robj or {})
            meta = json.loads(meta) if meta else {}
        except ValueError:
            st["unreadable"] += 1
            continue
        if not isinstance(obj, dict):
            continue
        rident = record_identifier(ident, obj)
        pub = parse_date(obj.get("datePublished") or date_col)          # as parse_schema_org
        created = parse_date(obj.get("dateCreated")) or pub
        if (pub or created) and rident not in harvest_dates:
            harvest_dates[rident] = (pub, created, src)
        added = set((meta.get("sources") or {})) - {"publisher"}
        if added:
            st["completed harvest items"] += 1
            completed.setdefault(rident, []).append((obj, added))

    cur.execute("SELECT identifier, id::text, publication_date, resource_creation_date FROM validate.records "
                "WHERE identifier = ANY(%s)", (list(completed),))
    records = {r[0]: r[1:] for r in cur.fetchall()}
    st["no validate record (e.g. removed by dedup)"] = len(set(completed) - set(records))
    cur.execute("SELECT identifier, id::text, publication_date, resource_creation_date FROM validate.records "
                "WHERE publication_date IS NULL OR resource_creation_date IS NULL")
    undated = {r[0]: r[1:] for r in cur.fetchall()}

    cur.execute("SELECT lower(trim(name)), id::text FROM validate.persons WHERE name IS NOT NULL")
    persons = dict(cur.fetchall())
    cur.execute("SELECT record_id::text, person_id::text FROM validate.record_person WHERE record_id = ANY(%s::uuid[])",
                ([r[0] for r in records.values()],))
    existing_links = set(cur.fetchall())

    dates, links, new_persons, date_src = {}, set(), {}, Counter()
    for ident, (rid, pub, created) in undated.items():
        if ident not in harvest_dates:
            continue
        hpub, hcreated, src = harvest_dates[ident]
        set_pub, set_created = pub is None and hpub is not None, created is None and hcreated is not None
        if set_pub or set_created:
            dates[rid] = (hpub, hcreated, set_pub, set_created)
            date_src[src] += set_pub
    for ident, items in completed.items():
        if ident not in records:
            continue
        rid = records[ident][0]
        for obj, added in items:
            if "author" in added:
                for a in obj.get("author") or []:
                    name = (a.get("name") if isinstance(a, dict) else str(a) or "").strip()
                    if len(name) <= 1:
                        continue
                    k = name.lower()
                    pid = persons.get(k) or new_persons.get(k, (None,))[0]
                    if not pid:
                        pid = str(uuid.uuid4())
                        new_persons[k] = (pid, name)
                    if (rid, pid) not in existing_links:
                        links.add((rid, pid))
    st["records: publication_date set"] = sum(1 for *_, p, _ in dates.values() if p)
    for src, n in date_src.most_common():
        if n:
            st[f"  of which from {src}"] = n
    st["records: resource_creation_date set"] = sum(1 for *_, c in dates.values() if c)
    st["records given authors"] = len({r for r, _ in links})
    st["record_person links added"] = len(links)
    st["persons new"] = len(new_persons)
    st["persons reused"] = len({p for _, p in links} - {v[0] for v in new_persons.values()})
    return dates, links, new_persons, st


def commit(conn, cur, dates, links, new_persons, backup_dir: Path) -> Path:
    if new_persons:
        execute_values(cur, "INSERT INTO validate.persons (id, name) VALUES %s", list(new_persons.values()), page_size=500)
    rows = [(rid, dp, dc, p, c) for rid, (dp, dc, p, c) in dates.items()]
    if rows:
        execute_values(cur, """UPDATE validate.records r
               SET publication_date = CASE WHEN u.set_pub AND r.publication_date IS NULL
                                           THEN u.dp ELSE r.publication_date END,
                   resource_creation_date = CASE WHEN u.set_created AND r.resource_creation_date IS NULL
                                                 THEN u.dc ELSE r.resource_creation_date END,
                   updated_at = NOW()
               FROM (VALUES %s) AS u(id, dp, dc, set_pub, set_created)
               WHERE r.id = u.id::uuid
                 AND ((u.set_pub AND r.publication_date IS NULL) OR (u.set_created AND r.resource_creation_date IS NULL))""",
                       rows, template="(%s, %s::timestamptz, %s::timestamptz, %s, %s)", page_size=500)
    inserted = []
    if links:
        inserted = execute_values(cur, """INSERT INTO validate.record_person (id, record_id, person_id)
               VALUES %s ON CONFLICT (record_id, person_id) DO NOTHING RETURNING id::text""",
                                  [(str(uuid.uuid4()), r, p) for r, p in sorted(links)],
                                  template="(%s::uuid, %s::uuid, %s::uuid)", page_size=500, fetch=True)
    backup = backup_dir / f"fill_validate_doi_{dt.datetime.now():%Y%m%d_%H%M%S}.json"
    backup.parent.mkdir(parents=True, exist_ok=True)
    backup.write_text(json.dumps({
        "publication_date_set": [r for r, (*_, p, _) in dates.items() if p],
        "resource_creation_date_set": [r for r, (*_, c) in dates.items() if c],
        "record_person_ids": [i for (i,) in inserted],
        "person_ids": [v[0] for v in new_persons.values()],
    }), encoding="utf-8")
    conn.commit()
    return backup


def undo(conn, cur, path: Path) -> None:
    b = json.loads(path.read_text(encoding="utf-8"))
    cur.execute("DELETE FROM validate.record_person WHERE id = ANY(%s::uuid[])", (b["record_person_ids"],))
    print(f"record_person rows deleted: {cur.rowcount:,}")
    cur.execute("""DELETE FROM validate.persons p WHERE p.id = ANY(%s::uuid[])
                   AND NOT EXISTS (SELECT 1 FROM validate.record_person rp WHERE rp.person_id = p.id)""", (b["person_ids"],))
    print(f"persons deleted (only those no other record uses): {cur.rowcount:,}")
    cur.execute("UPDATE validate.records SET publication_date = NULL WHERE id = ANY(%s::uuid[])", (b["publication_date_set"],))
    print(f"publication_date reset: {cur.rowcount:,}")
    cur.execute("UPDATE validate.records SET resource_creation_date = NULL WHERE id = ANY(%s::uuid[])",
                (b["resource_creation_date_set"],))
    print(f"resource_creation_date reset: {cur.rowcount:,}")
    conn.commit()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--commit", action="store_true", help="Write to validate (default: dry run, SELECTs only)")
    ap.add_argument("--undo", type=Path, help="Reverse a commit, from its backup file")
    ap.add_argument("--backup-dir", type=Path, default=DATA_DIR / "backups", help="Where --commit writes its undo file")
    a = ap.parse_args()
    conn = get_connection()
    conn.autocommit = False
    cur = conn.cursor()
    if a.undo:
        undo(conn, cur, a.undo)
        conn.close()
        return 0
    print("=" * 84)
    print(f"  STEP 9 RESULTS -> validate   [{'COMMIT' if a.commit else 'DRY RUN: SELECTs only'}]")
    print("=" * 84)
    dates, links, new_persons, st = plan(cur)
    for k, v in st.items():
        print(f"  {k:<44}{v:>8,}")
    if not a.commit:
        conn.rollback()
        conn.close()
        print("DRY RUN finished: nothing written. Use --commit to apply.")
        return 0
    backup = commit(conn, cur, dates, links, new_persons, a.backup_dir)
    conn.close()
    print(f"COMMITTED. Undo file: {backup}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
