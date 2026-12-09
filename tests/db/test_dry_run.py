"""X1 and D44 to D48 on the seeded throwaway database: a dry run changes nothing and reports honestly.

The runner is started as a real subprocess against the disposable database (never stage or dev).
Steps used: 12 to 15 (the clean stage), run in a sandbox copy of the repo (see conftest.sandbox).
"""
import json
import re
import subprocess
import sys

import pytest

from tests.db.conftest import snapshot

pytestmark = pytest.mark.db


def run_runner(sandbox, env, *args):
    """Run the sandbox copy of the runner: logs, status.json and data/ files stay inside the sandbox."""
    return subprocess.run([sys.executable, str(sandbox / "Pipeline/run_pipeline.py"), "--run", *args],
                          capture_output=True, text=True, cwd=sandbox, env=env, timeout=600)


def newest(sandbox, pattern):
    return max((sandbox / "Pipeline/logs").glob(pattern), key=lambda p: p.stat().st_mtime)


def test_x1_read_only_session_refuses_insert(pg, pg_env, monkeypatch):
    import psycopg2
    monkeypatch.setenv("PGOPTIONS", "-c default_transaction_read_only=on")
    conn = psycopg2.connect(**pg)
    with pytest.raises(psycopg2.errors.ReadOnlySqlTransaction):
        conn.cursor().execute("INSERT INTO validate.sources (id, name) VALUES (gen_random_uuid(), 'x')")
    conn.close()


def test_d44_to_d48_clean_stage_dry_run_changes_nothing(seeded, sandbox, offline_env):
    pg, pg_env, sb = seeded, offline_env, sandbox
    before = snapshot(pg)
    r = run_runner(sandbox, pg_env, "--only", "14", "15", "12", "13")
    out = r.stdout + r.stderr
    assert r.returncode == 0, out[-2000:]

    after = snapshot(pg)
    assert after[0] == before[0]            # D44 row counts of every table
    assert after[1:] == before[1:]          # D45 no new tables, columns or indexes

    report = newest(sandbox, "report_*_dry.md")      # D46 files written
    assert newest(sandbox, "run_*_dry.log").exists()
    status = json.loads((sb / "Pipeline/logs/status.json").read_text())
    assert status["finished"] is True and status["done"] == 4        # D46 / RP8

    text = report.read_text()               # D47 the numbers add up
    m = re.search(r"Steps: (\d+) run or listed: \*\*(\d+) OK\*\*, (\d+) skipped, \*\*(\d+) failed", text)
    total, ok, skipped, failed = map(int, m.groups())
    assert total == ok + skipped + failed == 4 and failed == 0

    assert len(json.loads((sb / "data/detected_duplicates_for_review.json").read_text())) == 10                    # D48 step 14 produced step 15's input
    assert "(session read-only)" in text


def test_dry_run_is_read_only_by_default_and_opt_out_is_visible(seeded, sandbox, offline_env):
    r = run_runner(sandbox, offline_env, "--only", "12")
    assert "(session read-only)" in newest(sandbox, "report_*_dry.md").read_text(), r.stdout[-500:]
    r = run_runner(sandbox, offline_env, "--only", "12", "--no-read-only")
    assert "(session read-only)" not in newest(sandbox, "report_*_dry.md").read_text()
