#!/usr/bin/env python3
"""
migrate_validate_to_metadata.py  (pipeline step 41)
--------------------------------------------------------------------------------
Publishes the `validate` schema as `metadata` in the database from .env.

What it does, in ONE transaction:
  1. pg_dump --schema-only of `validate` gives the DDL; it is rewritten for `metadata`.
  2. The current `metadata` schema is NOT dropped: it is renamed to
     `metadata_backup_<timestamp>` and stays as a full backup.
  3. A new `metadata` is created from the DDL and EVERY table of `validate` is copied into it
     (all tables found in `validate`, in foreign-key order; nothing is hard-coded).
  4. If a table is EMPTY in `validate` but had rows in the old `metadata` (landcover, landuse,
     recommendation_events, alembic_version, ...), those rows are carried over from the backup,
     so data that only lives in `metadata` is not lost. Foreign keys are respected: a nullable
     reference to a record that is gone is set to NULL, any other orphan row is skipped and
     counted.
  5. It prints a comparison (validate / old metadata / new metadata) and warns where the new
     table is smaller than the old one.

Dry run by default: everything runs and is then ROLLED BACK. Add --commit to keep it.
`validate` is only read. With MSP_READ_ONLY=1 it stops at the first write.

    python Migration/migrate_validate_to_metadata.py            # dry run (rolled back)
    python Migration/migrate_validate_to_metadata.py --commit   # apply

Needs `pg_dump` on the PATH and the right to rename/create schemas.
--------------------------------------------------------------------------------
"""
# --- Clean_MissionSoil-Data bootstrap: repo root on sys.path, .env loaded by common.db ---
import sys as _sys, pathlib as _pl
_ROOT = next(p for p in _pl.Path(__file__).resolve().parents if (p / "common" / "db.py").is_file())
if str(_ROOT) not in _sys.path:
    _sys.path.insert(0, str(_ROOT))
from common.db import db_config  # noqa: E402  (loads .env)
# --------------------------------------------------------------------------------------------
import argparse
import os
import re
import subprocess
from datetime import datetime

import psycopg2


def q(name):
    return '"' + name.replace('"', '""') + '"'


def list_tables(cur, schema):
    cur.execute("""SELECT table_name FROM information_schema.tables
                   WHERE table_schema = %s AND table_type = 'BASE TABLE'
                     AND table_name NOT LIKE 'records\\_backup\\_%%'""", (schema,))
    return sorted(r[0] for r in cur.fetchall())


def columns(cur, schema, table):
    cur.execute("""SELECT column_name FROM information_schema.columns
                   WHERE table_schema = %s AND table_name = %s ORDER BY ordinal_position""", (schema, table))
    return [r[0] for r in cur.fetchall()]


def count(cur, schema, table):
    cur.execute(f"SELECT count(*) FROM {q(schema)}.{q(table)}")
    return cur.fetchone()[0]


def fk_edges(cur, schema):
    """[(child_table, parent_table)] for foreign keys inside `schema` (self references ignored)."""
    cur.execute("""SELECT c.conrelid::regclass::text, c.confrelid::regclass::text
                   FROM pg_constraint c JOIN pg_namespace n ON n.oid = c.connamespace
                   WHERE c.contype = 'f' AND n.nspname = %s""", (schema,))
    strip = lambda t: t.split(".")[-1].strip('"')
    return [(strip(a), strip(b)) for a, b in cur.fetchall() if strip(a) != strip(b)]


def topo(tables, edges):
    """Parents before children. Raises if the foreign keys form a cycle."""
    deps = {t: {p for c, p in edges if c == t and p in tables} for t in tables}
    out, left = [], set(tables)
    while left:
        ready = sorted(t for t in left if not (deps[t] & left))
        if not ready:
            raise RuntimeError(f"foreign keys form a cycle among: {sorted(left)}")
        out += ready
        left -= set(ready)
    return out


def single_fks(cur, schema, table):
    """[(column, parent_table, parent_column, nullable)] for single-column foreign keys of a table."""
    cur.execute("""SELECT a.attname, cf.relname, af.attname, NOT a.attnotnull
                   FROM pg_constraint c
                   JOIN pg_class cl ON cl.oid = c.conrelid JOIN pg_namespace n ON n.oid = cl.relnamespace
                   JOIN pg_class cf ON cf.oid = c.confrelid
                   JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = c.conkey[1]
                   JOIN pg_attribute af ON af.attrelid = c.confrelid AND af.attnum = c.confkey[1]
                   WHERE c.contype = 'f' AND array_length(c.conkey, 1) = 1
                     AND n.nspname = %s AND cl.relname = %s""", (schema, table))
    return cur.fetchall()


def generate_ddl(cfg, source, target):
    """pg_dump DDL of `source`, rewritten for `target`."""
    env = dict(os.environ, PGPASSWORD=str(cfg["password"] or ""))
    cmd = ["pg_dump", "-h", str(cfg["host"]), "-p", str(cfg["port"]), "-U", str(cfg["user"]),
           "-d", str(cfg["dbname"]), f"--schema={source}", "--schema-only", "--no-owner", "--no-privileges",
           f"--exclude-table={source}.records_backup_*"]
    sql = subprocess.run(cmd, env=env, capture_output=True, text=True, check=True).stdout
    # drop psql meta-commands and the dump's session SET lines: a newer pg_dump writes settings
    # (e.g. transaction_timeout) that an older server rejects, and all names are schema-qualified anyway
    sql = "\n".join(l for l in sql.splitlines()
                    if not l.strip().startswith("\\") and not re.match(r"(?i)\s*(SET\s|SELECT pg_catalog\.set_config)", l))
    sql = re.sub(rf"CREATE SCHEMA {re.escape(source)};\n?", "", sql)
    return re.sub(rf"\b{re.escape(source)}\b", target, sql)


def copy_from_source(cur, source, target, table):
    cols = [c for c in columns(cur, source, table) if c in set(columns(cur, target, table))]
    cl = ", ".join(q(c) for c in cols)
    cur.execute(f"INSERT INTO {q(target)}.{q(table)} ({cl}) SELECT {cl} FROM {q(source)}.{q(table)}")
    return cur.rowcount


def preserve_from_backup(cur, backup, target, table):
    """Carry over rows of the old metadata table, respecting foreign keys. Returns (copied, skipped)."""
    cols = [c for c in columns(cur, backup, table) if c in set(columns(cur, target, table))]
    fks = {c: (p, pc, nullable) for c, p, pc, nullable in single_fks(cur, target, table)}
    sel, where = [], []
    for c in cols:
        if c in fks:
            p, pc, nullable = fks[c]
            ok = f"EXISTS (SELECT 1 FROM {q(target)}.{q(p)} x WHERE x.{q(pc)} = b.{q(c)})"
            if nullable:
                sel.append(f"CASE WHEN b.{q(c)} IS NULL OR {ok} THEN b.{q(c)} END")
                continue
            where.append(f"({ok})")
        sel.append(f"b.{q(c)}")
    sql = (f"INSERT INTO {q(target)}.{q(table)} ({', '.join(q(c) for c in cols)}) "
           f"SELECT {', '.join(sel)} FROM {q(backup)}.{q(table)} b"
           + (f" WHERE {' AND '.join(where)}" if where else ""))
    cur.execute(sql)
    copied = cur.rowcount
    return copied, count(cur, backup, table) - copied


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--commit", action="store_true", help="Keep the result (default: dry run, rolled back)")
    ap.add_argument("--source", default="validate")
    ap.add_argument("--target", default="metadata")
    a = ap.parse_args()
    source, target = a.source, a.target
    cfg = db_config()

    print("=" * 84)
    print(f"  MIGRATE '{source}' -> '{target}'   [{'COMMIT' if a.commit else 'DRY RUN, rolled back at the end'}]")
    print("=" * 84)
    print(f"Database: {cfg['dbname']}")

    print("\n[1/5] pg_dump DDL of the source schema ...")
    ddl = generate_ddl(cfg, source, target)
    print(f"      {len(ddl.splitlines())} lines of DDL")

    conn = psycopg2.connect(**cfg)
    conn.autocommit = False
    cur = conn.cursor()
    try:
        backup = None
        cur.execute("SELECT 1 FROM information_schema.schemata WHERE schema_name = %s", (target,))
        if cur.fetchone():
            if list_tables(cur, target):
                backup = f"{target}_backup_{datetime.now():%Y%m%d_%H%M%S}"
                print(f"\n[2/5] Existing '{target}' is kept as a backup: renamed to '{backup}'")
                cur.execute(f"ALTER SCHEMA {q(target)} RENAME TO {q(backup)}")
                cur.execute(f"CREATE SCHEMA {q(target)}")
            # an empty schema is reused as it is
        else:
            cur.execute(f"CREATE SCHEMA {q(target)}")

        print(f"\n[3/5] Creating the tables, keys and indexes in '{target}' ...")
        cur.execute(ddl)

        src_tables = list_tables(cur, source)
        missing = [t for t in src_tables if t not in set(list_tables(cur, target))]
        if missing:
            raise RuntimeError(f"tables of '{source}' missing after the DDL: {missing}")
        order = topo(src_tables, fk_edges(cur, target))

        print(f"\n[4/5] Copying {len(order)} tables in foreign-key order ...")
        old_counts = ({t: count(cur, backup, t) for t in list_tables(cur, backup)} if backup else {})
        report, skipped_total = [], {}
        for t in order:
            n_src = count(cur, source, t)
            how = ""
            if n_src > 0:
                n_new = copy_from_source(cur, source, target, t)
                how = "from validate"
            elif old_counts.get(t, 0) > 0:
                n_new, skipped = preserve_from_backup(cur, backup, target, t)
                how = "kept from old metadata" + (f" ({skipped:,} orphan rows skipped)" if skipped else "")
                if skipped:
                    skipped_total[t] = skipped
            else:
                n_new = 0
            report.append((t, n_src, old_counts.get(t), n_new, how))
            print(f"      {t:<26} {n_new:>10,}  {how}")

        # tables that exist only in the old metadata cannot be recreated from validate's DDL
        only_old = sorted(set(old_counts) - set(src_tables)) if backup else []

        print(f"\n[5/5] Comparison ({source} / old {target} / new {target})")
        print(f"      {'table':<26} {source:>10} {'old':>10} {'new':>10}  note")
        warn = []
        for t, n_src, n_old, n_new, how in report:
            note = ""
            if n_src and n_new != n_src:
                note = "MISMATCH with source"; warn.append(f"{t}: new {n_new:,} != {source} {n_src:,}")
            elif n_old is not None and n_new < n_old:
                note = f"smaller than old ({n_old - n_new:,} fewer)"
                warn.append(f"{t}: {n_old:,} rows before, {n_new:,} now")
            print(f"      {t:<26} {n_src:>10,} {('-' if n_old is None else format(n_old, ',')):>10} {n_new:>10,}  {note}")
        if only_old:
            print(f"\n      Tables only in the old metadata (not copied, still in '{backup}'): {', '.join(only_old)}")
            warn += [f"{t}: only in old metadata, left in {backup}" for t in only_old]

        print("\n" + "=" * 84)
        if warn:
            print("WARNINGS:\n  - " + "\n  - ".join(warn))
        if a.commit:
            conn.commit()
            print(f"COMMITTED. Old data is in schema '{backup}'." if backup else "COMMITTED.")
        else:
            conn.rollback()
            print("DRY RUN finished: everything was rolled back, nothing changed. Use --commit to apply.")
        print("=" * 84)
    except Exception as exc:
        conn.rollback()
        print(f"\n[ERROR] {exc}\nRolled back, nothing changed.")
        raise
    finally:
        cur.close()
        conn.close()


if __name__ == "__main__":
    main()
