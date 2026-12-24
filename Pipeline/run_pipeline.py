#!/usr/bin/env python3
"""
run_pipeline.py
--------------------------------------------------------------------------------
Runs the MissionSoil pipeline steps in order (see pipeline_dfd.html).

  python Pipeline/run_pipeline.py                      # list the steps, run nothing
  python Pipeline/run_pipeline.py --run                # DRY RUN of every step that has one
  python Pipeline/run_pipeline.py --run --stage clean  # dry run of one stage
  python Pipeline/run_pipeline.py --run --only 13      # dry run of one step
  python Pipeline/run_pipeline.py --run --live --only 13   # REAL run (writes to the DB)

Dry run: each step gets its own dry-run flag. Steps without a dry-run mode are
skipped (they would write), and the runner says so.
Live run: requires --live and asks you to type the database name to confirm
(--confirm-db NAME answers that for cron; see deploy/run_weekly.sh).
Every run writes a log to Pipeline/logs/, plus one log per step in steps_<run>/ and, for a
failed step, stepNN_<script>.ERROR.txt with the reason (copied to LAST_FAILURE.txt).
--------------------------------------------------------------------------------
"""
# --- Clean_MissionSoil-Data bootstrap ---
import sys as _sys, pathlib as _pl
_ROOT = next(p for p in _pl.Path(__file__).resolve().parents if (p / "common" / "db.py").is_file())
if str(_ROOT) not in _sys.path:
    _sys.path.insert(0, str(_ROOT))
from common.db import db_config, is_read_only  # noqa: E402
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parent))
import failure_log  # noqa: E402  (next to this script)
# ----------------------------------------

import argparse
import json
import re
import os
import shlex
import shutil
import signal
import subprocess
import threading
import sys
import time
from datetime import datetime

_SV = "Augmentation/SoilVoc"
_TTL = f"{_SV}/vocab/SoilVoc.ttl"
_LEVELS = f"{_SV}/04_soilvoc_hierarchy/outputs/soilvoc_keywords_by_level.csv"
_TREE = f"{_SV}/04_soilvoc_hierarchy/outputs/soilvoc_hierarchy.json"
_BF = "Augmentation/Backfill"
_MC = f"{_BF}/output/dryrun/messy_cleanup"
_MC_CSV = _MC + "_before_after.csv"
_HC = f"{_BF}/output/dryrun/html_cleanup"      # focused HTML-only title/abstract pass (36)
_PH = "xx,x,xxx,-,NA,2022"                      # abstract values treated as empty
_DE = f"{_BF}/output/url/url_candidates_DE.csv"  # written by step 40

# n, stage, script, dry-run args (None = no dry-run mode), live args
STEPS = [
    (1,  "harvest",   "Harvesting/Projects_Registry/harvest_esdac_projects.py",          None,                 []),
    (2,  "harvest",   "Harvesting/EUFarmbook/harvest_eufarmbook_projects.py",            None,                 []),
    (3,  "harvest",   "Harvesting/EUCAP/harvest_eucap_projects.py",                      ["--dry-run"],        []),
    (4,  "harvest",   "Harvesting/CORDIS/harvest_cordis_project_metadata.py",            None,                 []),
    (5,  "harvest",   "Harvesting/EUFarmbook/harvest_eufarmbook_contributions.py",       None,                 []),
    (6,  "harvest",   "Harvesting/EUCAP/harvest_eucap_practice_abstracts.py",            None,                 []),
    (7,  "harvest",   "Harvesting/Solar_API/harvest_solr_records.py",                    ["--dry-run"],        []),
    (8,  "augment",   "Augmentation/Enrichment/enrich_missing_abstracts.py",             ["--dry-run", "--workers", "4"], ["--workers", "12"]),
    # DOI completer (ported from SoilWise harvesters-main/doi-completer): date and authors from
    # Crossref / DataCite / OpenAIRE for DOI items that lack them, before harmonizing.
    (9,  "augment",   "Augmentation/Enrichment/complete_doi_metadata.py",               [],                   ["--commit"]),
    (10,  "harmonize", "Harmonize/harmonize_projects_to_validate.py",                     ["--dry-run"],        []),
    (11, "harmonize", "Harmonize/harmonize_all_to_validate.py",                          ["--dry-run"],        []),
    (12, "harmonize", "Harmonize/insert_eucap_practices.py",                             ["--dry-run"],        []),
    (13, "clean",     "Augmentation/Cleanning-Scripts/clean_stage_subjects.py",          [],                   ["--commit"]),
    (14, "clean",     "Augmentation/Cleanning-Scripts/clean_record_languages.py",        [],                   ["--commit"]),
    (15, "clean",     "Augmentation/Cleanning-Scripts/detect_duplicates.py",             [],                   []),   # writes data/detected_duplicates_for_review.json for step 16
    (16, "clean",     "Augmentation/Cleanning-Scripts/clean_and_deduplicate_kh_dev.py",  ["--dry-run"],        []),
    (17, "types",     "Augmentation/Resource_Types/fetch_soilwise_records.py",           None,                 []),
    (18, "types",     "Augmentation/Resource_Types/fetch_msp_kh_records.py",             [],                   []),
    (19, "types",     "Augmentation/Resource_Types/compare_msp_vs_ogc_types.py",         [],                   []),
    (20, "types",     "Augmentation/Resource_Types/resolve_types_from_doi_registries.py", [],                  []),
    (21, "types",     "Augmentation/Resource_Types/update_resource_types_from_ogc.py",   [],                   ["--execute"]),
    (22, "types",     "Augmentation/Resource_Types/resolve_neither_and_unresolved.py",   [],                   ["--execute"]),
    # SoilVoc (Augmentation/SoilVoc, from soil-vocabs/tasks): runs after cleaning, because
    # record_soilvoc rows are deleted with their record (ON DELETE CASCADE) by step 16.
    (23, "soilvoc",   f"{_SV}/04_soilvoc_hierarchy/scripts/soilvoc_levels.py",            [_TTL, _LEVELS],      [_TTL, _LEVELS]),
    (24, "soilvoc",   f"{_SV}/04_soilvoc_hierarchy/scripts/soilvoc_json.py",              [_LEVELS, _TREE],     [_LEVELS, _TREE]),
    (25, "soilvoc",   f"{_SV}/06_keyword_cleaning/scripts/clean_subjects.py",             ["--db", "1"],        ["--db", "1"]),
    (26, "soilvoc",   f"{_SV}/06_keyword_cleaning/scripts/review_inside_keywords.py",     [],                   []),
    (27, "soilvoc",   f"{_SV}/07_populate_soilvoc_db/scripts/create_soilvoc_tables.py",   None,                 []),
    (28, "soilvoc",   f"{_SV}/07_populate_soilvoc_db/scripts/load_soilvoc.py",            None,                 []),
    (29, "soilvoc",   f"{_SV}/07_populate_soilvoc_db/scripts/build_soilvoc_links.py",     [],                   []),
    (30, "soilvoc",   f"{_SV}/07_populate_soilvoc_db/scripts/build_record_soilvoc.py",    [],                   []),
    (31, "soilvoc",   f"{_SV}/07_populate_soilvoc_db/scripts/load_record_soilvoc.py",     None,                 []),
    (32, "soilvoc",   f"{_SV}/07_populate_soilvoc_db/scripts/check_soilvoc_vs_json.py",   [],                   []),
    # Backfill (Augmentation/Backfill, from github.com/ahmadkhanraj01/SoilWise_metadata_backfill,
    # without crosscheck/): text cleanup, empty abstracts, records.url, distributions.
    (33, "backfill",  f"{_BF}/url/test_url_rules.py",                                    [],                   []),
    (34, "backfill",  f"{_BF}/cleanup/find_messy.py",                                    ["--force"],          ["--force"]),
    (35, "backfill",  f"{_BF}/cleanup/dry_run.py",                                       ["--out-prefix", _MC, "--force"], ["--out-prefix", _MC, "--force"]),
    # 36: focused HTML-only alternative to 35, for title/abstract markup (HTML/JATS).
    # It only writes a review CSV in both modes; applying stays manual via apply_cleanup.py.
    (36, "backfill",  f"{_BF}/cleanup/clean_html_text.py",                               ["--out-prefix", _HC, "--force"], ["--out-prefix", _HC, "--force"]),
    (37, "backfill",  f"{_BF}/cleanup/analyse_diff.py",                                  [_MC_CSV],            [_MC_CSV]),
    (38, "backfill",  f"{_BF}/cleanup/verify_diff.py",                                   [_MC_CSV],            [_MC_CSV]),
    (39, "backfill",  f"{_BF}/abstracts/fill_abstract_from_title.py",                    ["--placeholders", _PH], ["--placeholders", _PH, "--apply"]),
    (40, "backfill",  f"{_BF}/url/find_urls_external.py",                                [],                   []),
    (41, "backfill",  f"{_BF}/url/build_url_column.py",                                  ["--candidates", _DE], ["--candidates", _DE, "--apply"]),
    (42, "backfill",  f"{_BF}/url/add_missing_distributions.py",                         [],                   ["--apply"]),
    (43, "backfill",  f"{_BF}/url/compare_url_accessurl.py",                             [],                   []),
    # Crossborder (Augmentation/Crossborder, from K2X/polygons): records.spatial bbox -> countries
    # covered -> validate.record_crossborder. After cleaning, since rows go with their record (CASCADE).
    (44, "spatial",   "Augmentation/Crossborder/compute_crossborder.py",                 ["--dry-run"],        []),
    # Land cover / land use (Augmentation/LandClass, from K2X/landcover-landuse-classifier): fills
    # validate.record_landcover / record_landuse: carry-over from metadata by identifier, the score
    # cache, then Mistral for the rest. After dedup (CASCADE) and step 39 (abstracts), before the migration.
    (45, "landclass", "Augmentation/LandClass/classify_land.py",                         [],                   ["--commit"]),
    (46, "migrate",   "Migration/migrate_validate_to_metadata.py",                       [],                   ["--commit"]),
    # A rebuild gives the records new ids, so step 46 drops the metadata-only links
    # (recommendation_events, and landcover/landuse rows step 45 did not fill): relink them by identifier.
    (47, "migrate",   "Migration/relink_metadata_links.py",                              [],                   ["--commit"]),
]
# Backfill: 33-38, 40 and 43 only read the DB (and write files under Augmentation/Backfill/output, docs).
# 36 is the focused HTML-only title/abstract pass; it writes output/dryrun/html_cleanup_before_after.csv.
# 38 exits 1 when the cleanup diff needs a person to review it, which stops the run (use --keep-going).
# 39, 41, 42 are dry runs unless --live (then --apply). Not in the runner on purpose:
#   cleanup/apply_cleanup.py      needs a signed-off diff and its counts (--expect-records/--expect-rows)
#   url/check_urls*.py, url_check_ui.py   long HTTP checks of every URL
#   url/apply_source_urls.py, fix_source_urls_unescape.py, add_source_distributions.py
#                                 one-off 2026-10-07 pass; its input CSVs are not in the repo
#   diagnostics/*                 one-off inspectors
# Step 15 only reads the DB and writes data/detected_duplicates_for_review.json for step 16.
# Steps 17, 19 and 20 only read external/local files and write local files, so their
# "dry run" is the real run. Step 18 only reads the DB and writes a local JSON.
# Steps 23-26, 29, 30 and 32 only read the DB (read-only sessions) and write local files.
# Not in the runner on purpose: 07 make_review_sheet.py (rewrites review_sheet.csv and so
# would erase verdicts people filled in), and the analysis tasks 01, 03, 05.


# Steps that accept --limit N (a subset of records); the others are fast DB reads.
# Step 9: --limit caps the items looked up. Step 45: --limit caps the records sent to Mistral
# (a live trial run: --live --only 45 --limit 50).
LIMIT_STEPS = {8, 9, 20, 35, 36, 40, 45}
# Slow network-bound steps get a longer default timeout than --timeout (the runner's
# 30 min default is too short for a full EU CAP crawl or a 30k-record DOI enrichment).
# Step 45 classifies about 0.43 records/s with Mistral: a first full run on dev takes about 12 h.
# Step 17 downloads the whole catalogue, about 25 min.
# Steps 2 to 4 read about 430, 450 and 900 projects one page at a time; step 5 reads up to 1,500 new
# contributions (about 7 s each) plus the project lists.
STEP_TIMEOUTS = {2: 2 * 3600, 3: 2 * 3600, 4: 2 * 3600, 5: 6 * 3600, 6: 2 * 3600, 8: 4 * 3600, 9: 2 * 3600, 17: 2 * 3600, 45: 24 * 3600}
# Steps 46 and 47 do their "dry run" inside one transaction that always rolls back
# (46 renames/copies, 47 builds a temp id map); they need a writable session even in a dry pipeline run.
WRITE_DRYRUN_STEPS = {46, 47}
# Rough seconds per step for a 1,000-record run; used only for the ETA in the progress page.
EXPECTED = {8: 60, 9: 60, 18: 120, 19: 60, 35: 90, 36: 30, 40: 300, 20: 300, 25: 30, 29: 30, 30: 30}
DEFAULT_EXPECTED = 15


LIMIT_OUT = "_limit_run"   # a --limit run writes here, never over the full output files


def limited_cmd(n, cmd, limit):
    """Add --limit N and point the step's output files at a _limit_run folder (step 8 writes none)."""
    cmd = cmd + ["--limit", str(limit)]
    if n == 20:
        cmd += ["--outfile", str(_ROOT / "data" / LIMIT_OUT / "msp_type_mismatches_with_correct_type.csv")]
    elif n == 35:
        i = cmd.index("--out-prefix") + 1
        cmd[i] = str(_ROOT / _BF / "output" / "dryrun" / LIMIT_OUT / "messy_cleanup")
    elif n == 36:
        i = cmd.index("--out-prefix") + 1
        cmd[i] = str(_ROOT / _BF / "output" / "dryrun" / LIMIT_OUT / "html_cleanup")
    elif n == 40:
        cmd += ["--out", str(_ROOT / _BF / "output" / "url" / LIMIT_OUT / "url_candidates_DE.csv")]
    return cmd


def kill_group(proc):
    """Stop a step and everything it started (e.g. the Chromium of the EU-FarmBook harvesters)."""
    try:
        os.killpg(proc.pid, signal.SIGKILL)      # start_new_session makes the step its own group leader
    except (ProcessLookupError, PermissionError):
        proc.kill()


def resume_command(args, steps, n):
    """The command that continues a stopped run at step n."""
    wrapper = os.environ.get("PIPELINE_RESUME_CMD")          # set by deploy/run_weekly.sh
    if wrapper:
        return f"{wrapper} --from-step {n}"
    cmd = ["python", "Pipeline/run_pipeline.py", "--run"]
    if args.live:
        cmd.append("--live")
    if args.confirm_db:
        cmd += ["--confirm-db", args.confirm_db]
    if args.stage:
        cmd += ["--stage", args.stage]
    if args.only:
        cmd += ["--only", *[str(s[0]) for s in steps if s[0] >= n]]
    else:
        cmd += ["--from-step", str(n)]
        if args.to_step:
            cmd += ["--to-step", str(args.to_step)]
    if args.limit:
        cmd += ["--limit", str(args.limit)]
    return shlex.join(cmd)


def select_steps(steps, stage=None, only=None, auto_36=True, from_step=None, to_step=None):
    """Filter STEPS for --stage / --only / --from-step / --to-step, keeping step 36 with step 35.

    A full run already picks up 36 (it sits right after 35 in STEPS). This makes
    ``--only 35`` do the same, because forgetting 36 leaves the HTML-only review
    CSV stale. Pass ``auto_36=False`` (the --no-36 flag) to opt out.
    """
    chosen = [s for s in steps
              if (not stage or s[1] == stage) and (not only or str(s[0]) in only)]
    numbers = {s[0] for s in chosen}
    if auto_36 and 36 not in numbers and 35 in numbers:
        i = next(i for i, s in enumerate(chosen) if s[0] == 35) + 1
        chosen.insert(i, next(s for s in steps if s[0] == 36))
    return [s for s in chosen if (from_step or s[0]) <= s[0] <= (to_step or s[0])]


def parse_progress(line):
    """(done, total) from "Progress: 300/1000", "[3/10]" or a tqdm "n/m [" line, else None."""
    m = re.search(r"(?i)progress\D{0,3}(\d[\d,]*)\s*/\s*(\d[\d,]*)", line) or \
        re.search(r"\[(\d+)/(\d+)\]", line) or re.search(r"\b(\d+)/(\d+)\s*\[", line)
    if m and int(m[2].replace(",", "")):
        return int(m[1].replace(",", "")), int(m[2].replace(",", ""))
    return None


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--run", action="store_true", help="Execute the selected steps (default: just list them)")
    ap.add_argument("--live", action="store_true", help="Real run instead of dry run (writes to the DB)")
    ap.add_argument("--stage", choices=sorted({s[1] for s in STEPS}), help="Only this stage")
    ap.add_argument("--only", type=str, nargs="+", help="Only these step numbers (e.g. 13 14)")
    ap.add_argument("--from-step", type=int, metavar="N", help="Start at step N (resume a stopped run)")
    ap.add_argument("--to-step", type=int, metavar="N", help="Stop after step N")
    ap.add_argument("--confirm-db", metavar="NAME",
                    help="With --live: the database name, instead of typing it (for cron). Must match .env")
    ap.add_argument("--no-read-only", action="store_true",
                    help="Dry runs are read-only by default (MSP_READ_ONLY=1: PostgreSQL refuses every write). "
                         "Use this to let dry runs write inside their own rolled-back transaction, as before")
    ap.add_argument("--keep-going", action="store_true", help="Continue after a failed step")
    ap.add_argument("--no-36", action="store_true",
                    help="Do not run step 36 (HTML-only pass) automatically when step 35 is selected")
    ap.add_argument("--limit", type=int, default=0,
                    help="Use only N records in steps 8, 9, 20, 35, 36, 40, 45 (the slow, API-bound ones)")
    ap.add_argument("--timeout", type=int, default=1800, help="Seconds allowed per step (default 1800)")
    args = ap.parse_args()

    last = STEPS[-1][0]
    lo, hi = args.from_step if args.from_step is not None else 1, args.to_step if args.to_step is not None else last
    if not 1 <= lo <= hi <= last:
        ap.error(f"--from-step / --to-step must be between 1 and {last}, and from-step not after to-step")
    steps = select_steps(STEPS, args.stage, args.only, auto_36=not args.no_36, from_step=lo, to_step=hi)
    cfg = db_config()

    if not args.run:
        print(f"Database from .env: {cfg['dbname']} @ {cfg['host']}:{cfg['port']}\n")
        for n, stage, script, dry, live in steps:
            mode = "dry-run: " + (" ".join(dry) or "(default)") if dry is not None else "no dry-run (skipped in dry runs)"
            print(f"  {str(n):>3}  {stage:<9}  {script:<66} {mode}")
        print("\nAdd --run to execute (dry run), --run --live for a real run.")
        return 0

    if args.live and args.confirm_db is not None:
        if args.confirm_db != cfg["dbname"]:
            print(f"Cancelled: --confirm-db is '{args.confirm_db}' but .env points at '{cfg['dbname']}'.")
            return 1
    elif args.live:
        typed = input(f"LIVE run writes to '{cfg['dbname']}' on {cfg['host']}. Type the database name to continue: ")
        if typed.strip() != cfg["dbname"]:
            print("Cancelled.")
            return 1

    read_only = (not args.live and not args.no_read_only) or is_read_only()   # dry runs cannot write by default

    log_dir = _ROOT / "Pipeline" / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    stamp = f"{datetime.now():%Y%m%d_%H%M%S}_{'live' if args.live else 'dry'}"
    log_path = log_dir / f"run_{stamp}.log"
    report_path = log_dir / f"report_{stamp}.md"
    steps_dir = log_dir / f"steps_{stamp}"
    steps_dir.mkdir(exist_ok=True)
    clean = failure_log.secret_masker(cfg, os.environ)
    try:
        from tqdm import tqdm
    except ImportError:
        tqdm = None
    bar = tqdm(total=len(steps), unit="step", desc="pipeline", dynamic_ncols=True, position=0,
               disable=None) if tqdm else None
    say = (bar.write if bar else print)
    t_start = datetime.now()
    summary = []   # (n, script, status, seconds, detail)
    cur_step = None
    failures, warnings = [], []   # (n, name, reason, file) / (n, name, lines)
    status_path = log_dir / "status.json"

    def write_status(finished=False):
        """Progress for Pipeline/progress_ui.py: done steps, the current one, and an ETA."""
        exp = {n: EXPECTED.get(n, DEFAULT_EXPECTED) for n, *_ in steps}
        done_n = {x[0] for x in summary}
        actual = sum(x[3] for x in summary if x[2] != "SKIPPED")
        planned = sum(exp[x[0]] for x in summary if x[2] != "SKIPPED") or 1
        k = min(max(actual / planned, 0.3), 5)          # calibrate with how fast the done steps ran
        left = sum(exp[n] for n, *_ in steps if n not in done_n and not (cur_step and n == cur_step[0]))
        cur_left = 0
        if cur_step and not finished:
            el = time.time() - cur_step[2]
            pr = cur_step[4]
            if pr and pr[0] > 0:   # the step reports N/M: extrapolate from its own speed
                cur_left = max(el * (pr[1] - pr[0]) / pr[0], 1)
                k = 1.0 if not summary else k
            else:
                cur_left = max(exp[cur_step[0]] * k - el, 5)
        status_path.write_text(json.dumps({
            "mode": "live" if args.live else "dry run", "db": cfg["dbname"], "limit": args.limit,
            "started": t_start.timestamp(), "now": time.time(), "finished": finished,
            "total": len(steps), "done": sum(x[2] != "NOT RUN" for x in summary),
            "current": ({"n": cur_step[0], "name": cur_step[1], "since": cur_step[2], "line": cur_step[3],
                         "progress": list(cur_step[4]) if cur_step[4] else None}
                        if cur_step and not finished else None),
            "eta_seconds": 0 if finished else round(left * k + cur_left),
            "steps": [{"n": n, "name": sc.rsplit("/", 1)[-1], "status": st, "secs": round(t, 1)} for n, sc, st, t, _ in summary],
            "pending": [n for n, *_ in steps if n not in done_n],
        }), encoding="utf-8")
    write_status()
    with open(log_path, "w", encoding="utf-8") as log:
        for i, (n, stage, script, dry, live) in enumerate(steps, 1):
            name = script.rsplit("/", 1)[-1]
            if not args.live and dry is None:
                summary.append((n, script, "SKIPPED", 0.0, "no dry-run mode (it would write)"))
                write_status()
                say(f"[{i}/{len(steps)}] step {str(n):>3} {name:<45} SKIPPED (no dry-run)")
                if bar: bar.update(1)
                continue
            if bar: bar.set_description(f"now: step {n} ({stage}) {name}")
            say(f"[{i}/{len(steps)}] step {str(n):>3} {name:<45} running ...")
            cmd = [sys.executable, str(_ROOT / script)] + (live if args.live else dry)
            if args.limit and n in LIMIT_STEPS:
                cmd = limited_cmd(n, cmd, args.limit)
            # Use the longer per-step default unless the caller explicitly chose another timeout.
            step_timeout = STEP_TIMEOUTS.get(n, args.timeout) if args.timeout == 1800 else args.timeout
            t0 = time.time()
            cur_step = (n, name, t0, "", None)
            write_status()
            log.write(f"\n=== Step {n}: {' '.join(cmd)}\n"); log.flush()
            # Stream the step's output live: a reader thread collects the lines, this loop keeps the
            # status file (last line, "N/M" progress) fresh and enforces the timeout.
            env = dict(os.environ, PYTHONUNBUFFERED="1")
            if read_only and n not in WRITE_DRYRUN_STEPS:
                env["MSP_READ_ONLY"] = "1"
            proc = subprocess.Popen(cmd, cwd=_ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    text=True, encoding="utf-8", errors="replace", bufsize=1, env=env,
                                    start_new_session=True)
            buf, prog, seen, lastline = [], None, 0, ""
            sbar = None   # second bar: records of the current step, with a rate (rec/s)
            reader = threading.Thread(target=lambda: [buf.append(l) for l in proc.stdout], daemon=True)
            reader.start()
            timed_out = interrupted = False
            step_log = steps_dir / f"step{n:02d}_{name.rsplit('.', 1)[0]}.log"
            with open(step_log, "w", encoding="utf-8") as slog:
                def drain():
                    """Write the new lines to both logs now, so they survive if the runner itself dies."""
                    nonlocal seen
                    chunk, seen = buf[seen:], len(buf)
                    text = clean("".join(chunk))
                    for f in (log, slog):
                        f.write(text); f.flush()
                    return text.replace("\r", "\n").splitlines()

                try:
                    while reader.is_alive():
                        reader.join(1.0)
                        new = drain()
                        for ln in new:   # only "Progress: 300/1000", "[3/10]" or tqdm "n/m [" lines, never DOIs
                            prog = parse_progress(ln) or prog
                        if new and tqdm and prog:
                            if sbar is None:
                                sbar = tqdm(total=prog[1], unit="rec", desc=f"  step {n} records",
                                            leave=False, dynamic_ncols=True, position=1, disable=None)
                            sbar.total = prog[1]
                            d = prog[0] - sbar.n
                            sbar.update(d) if d > 0 else sbar.refresh()
                        shown = [x for x in new if x.strip()]
                        if shown:
                            lastline = shown[-1].strip()[:160]
                        cur_step = (n, name, t0, lastline, prog)
                        write_status()
                        if time.time() - t0 > step_timeout:
                            timed_out = True
                            break
                    if not timed_out:
                        proc.wait()
                except KeyboardInterrupt:        # Ctrl+C, or SIGTERM (see the end of this file)
                    interrupted = True
                if timed_out or interrupted:
                    kill_group(proc)
                    proc.wait()
                reader.join(5)
                drain()
            if sbar: sbar.close()
            out, rc = clean("".join(buf)), (None if timed_out else proc.returncode)
            secs = time.time() - t0
            lines = [l.strip() for l in out.splitlines() if l.strip()]
            handled = failure_log.error_lines(out)
            if interrupted:
                status, detail = "INTERRUPTED", "the run was stopped (Ctrl+C, kill or server shutdown)"
            elif rc is None:
                status, detail = "TIMEOUT", failure_log.extract_reason(out, None, step_timeout)
            elif rc == 0:
                status, detail = "OK", (lines[-1] if lines else "")
                if handled:
                    status = f"OK ({len(handled)} warning{'s' if len(handled) > 1 else ''})"
                    warnings.append((n, name, handled))
            elif read_only and ("read-only transaction" in out or "ReadOnlySqlTransaction" in out):
                status, detail = "OK (read-only)", "ran up to its first write, which the read-only session blocked"
            else:
                status = f"FAILED ({failure_log.signal_name(rc) if rc < 0 else f'exit {rc}'})"
                detail = failure_log.extract_reason(out, rc)
            if not status.startswith("OK"):
                err_file = step_log.with_suffix(".ERROR.txt")
                failure_log.write_error_file(
                    err_file, n=n, stage=stage, name=name, status=status, secs=secs, reason=detail,
                    command=clean(shlex.join(cmd)), resume=resume_command(args, steps, n), output=out,
                    log_name=step_log.relative_to(_ROOT))
                shutil.copyfile(err_file, log_dir / "LAST_FAILURE.txt")
                failures.append((n, name, detail, err_file))
            detail = detail[:200].replace("|", "/")
            summary.append((n, script, status, secs, detail))
            say(f"[{i}/{len(steps)}] step {str(n):>3} {name:<45} {status}  ({secs:.1f}s)")
            cur_step = None
            write_status()
            if bar: bar.update(1)
            if interrupted or (not status.startswith("OK") and not args.keep_going):
                break
        for n, _, script, *_ in steps[len(summary):]:
            summary.append((n, script, "NOT RUN", 0.0, "an earlier step stopped the run"))
    if bar: bar.close()
    write_status(finished=True)

    good = lambda st: st.startswith("OK")
    n_ok = sum(good(x[2]) for x in summary); n_skip = sum(x[2] == "SKIPPED" for x in summary)
    n_bad = len(failures); n_not_run = sum(x[2] == "NOT RUN" for x in summary)
    lines = [f"# Pipeline report ({'LIVE' if args.live else 'dry run'})", "",
             f"- Database: `{cfg['dbname']}`, schema `validate`" + (" (session read-only)" if read_only else ""),
             f"- Started {t_start:%Y-%m-%d %H:%M:%S}, finished {datetime.now():%H:%M:%S}, "
             f"total {sum(x[3] for x in summary):.0f}s",
             f"- Steps: {len(summary)} run or listed: **{n_ok} OK**, {n_skip} skipped, **{n_bad} failed**"
             + (f", {n_not_run} not run" if n_not_run else ""), "",
             "| Step | Script | Status | Time | Detail |", "|---:|---|---|---:|---|"]
    lines += [f"| {n} | `{sc.rsplit('/', 1)[-1]}` | {st} | {t:.1f}s | {d} |" for n, sc, st, t, d in summary]
    if failures:
        lines += ["", "## Failures", ""]
        for n, name, reason, f in failures:
            lines += [f"- **Step {n} `{name}`**: {reason}", f"  - Details: `{f.relative_to(_ROOT)}`"]
        lines += ["", f"Resume after fixing the cause: `{resume_command(args, steps, failures[0][0])}`"]
    if warnings:
        lines += ["", "## Warnings (the step finished, but reported these errors)", ""]
        for n, name, found in warnings:
            lines += [f"- **Step {n} `{name}`**: {len(found)}"] + [f"  - {l[:300]}" for l in found[:10]]
            if len(found) > 10:
                lines.append(f"  - ... and {len(found) - 10} more in `{steps_dir.relative_to(_ROOT)}/`")
    lines += ["", f"Full output: `{log_path.relative_to(_ROOT)}`", ""]
    report_path.write_text("\n".join(lines), encoding="utf-8")

    print("\n" + "=" * 90)
    for n, script, status, secs, _ in summary:
        print(f"  {str(n):>3}  {status:<22} {secs:>7.1f}s  {script}")
    for n, name, reason, f in failures:
        print(f"\nFAILED step {n} {name}\n  Reason:  {reason}\n  Details: {f}")
    if failures:
        print(f"  Resume:  {resume_command(args, steps, failures[0][0])}")
    print(f"\nLog:    {log_path}\nReport: {report_path}")
    return 0 if n_bad == 0 else 1


def _stop(signum, frame):
    raise KeyboardInterrupt


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, _stop)     # a kill or server shutdown still stops the step and writes the report
    raise SystemExit(main())
