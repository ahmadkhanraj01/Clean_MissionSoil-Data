#!/usr/bin/env python3
"""
preflight.py: checks everything a scheduled run needs, before step 1 writes anything.

Prints every problem at once with its fix ("PROBLEM ..."), and exits 1 if there is one.
It only connects and runs SELECT 1; nothing is written.

    python deploy/preflight.py [--dry-run] [--from-step N]
"""
import argparse
import importlib
import os
import pathlib
import shutil
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "Pipeline")]
MODULES = ["psycopg2", "dotenv", "requests", "httpx", "bs4", "yaml", "pandas", "tqdm", "playwright", "rdflib",
           "ftfy", "geopandas", "shapely"]
MIN_FREE_GB = 5
LAST_BROWSER_STEP = 5      # steps 2 and 5 (EU-FarmBook) need Chromium


def check_modules():
    bad = []
    for m in MODULES:
        try:
            importlib.import_module(m)
        except Exception as e:
            bad.append(f"{m} ({type(e).__name__})")
    return f"Python libraries cannot be imported: {', '.join(bad)}. Fix: pip install -r requirements.txt" if bad else None


def check_settings(env, dry_run):
    """Problems in the .env values. env is a dict, after common.db has loaded it."""
    problems = []
    db, allowed = env.get("DB_NAME"), env.get("PIPELINE_DB")
    if not allowed:
        problems.append("PIPELINE_DB is not set in .env")
    elif allowed != db:
        problems.append(f"PIPELINE_DB is '{allowed}' but the DB settings point at '{db}'. Fix: make them agree in .env")
    missing = [f"DB_{k}1" for k in ("HOST", "NAME", "USER", "PASSWORD") if not env.get(f"DB_{k}1")]
    if missing:
        problems.append(f"{', '.join(missing)} not set in .env (the SoilVoc steps read exactly these names)")
    elif env["DB_NAME1"] != db:
        problems.append(f"DB_NAME1 is '{env['DB_NAME1']}' but DB_NAME is '{db}': steps would use two databases")
    if dry_run:
        return problems
    if db != "msp-kh-stage" and env.get("MSP_ALLOW_NON_STAGE") != "1":
        problems.append(f"steps 27, 28 and 31 refuse '{db}'. Fix: set MSP_ALLOW_NON_STAGE=1 in .env if that is intended")
    if env.get("MSP_READ_ONLY") == "1":
        problems.append("MSP_READ_ONLY=1 is set: a live run could not write. Fix: remove it from .env")
    if not env.get("MISTRAL_API_KEY"):
        problems.append("MISTRAL_API_KEY is not set in .env (step 45 needs it)")
    return problems


def check_database():
    import psycopg2
    from common.db import db_config
    from failure_log import secret_masker
    cfg = db_config()
    try:
        conn = psycopg2.connect(**cfg, connect_timeout=15)
        conn.cursor().execute("SELECT 1")
        conn.close()
    except Exception as e:
        reason = " ".join(secret_masker(cfg, os.environ)(str(e)).split())
        return f"cannot connect to database '{cfg['dbname']}': {reason}"
    return None


def check_chromium():
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            p.chromium.launch(headless=True).close()
    except Exception as e:
        first = next((l.strip() for l in str(e).splitlines() if l.strip()), type(e).__name__)
        return f"Chromium does not start: {first} Fix: playwright install --with-deps chromium"
    return None


def check_disk(path=ROOT):
    free = shutil.disk_usage(path).free / 1e9
    return f"only {free:.1f} GB free disk space, {MIN_FREE_GB} GB needed" if free < MIN_FREE_GB else None


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dry-run", action="store_true", help="Skip the checks only a live run needs")
    ap.add_argument("--from-step", type=int, default=1)
    a = ap.parse_args()

    problems = [p for p in (check_modules(), check_disk()) if p]
    try:
        import common.db  # noqa: F401  (loads .env)
    except ImportError as e:
        problems.append(f"common/db.py cannot be loaded: {e}")
    else:
        problems += check_settings(os.environ, a.dry_run)
        problems += [p for p in (check_database(),) if p]
    if not a.dry_run and a.from_step <= LAST_BROWSER_STEP:
        problems += [p for p in (check_chromium(),) if p]
    if not shutil.which("pg_dump"):
        print("NOTE     pg_dump is not installed: publishing (step 46, by hand) needs it")
    for p in problems:
        print(f"PROBLEM  {p}")
    print("Preflight: " + (f"{len(problems)} problem(s)" if problems else "OK"))
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
