"""D1 to D47 on the seed database: one full dry run of all 44 numbered steps + 34b, in a sandbox copy of the repo.

* The runner runs against the throwaway PostgreSQL only; external APIs are blocked (dead proxy).
* The sandbox copy means no real file in data/ or output/ is overwritten.
* The expected status of every step is written down below. A change of status is a decision: update the table.
"""
import json
import re
import subprocess
import sys

import pytest

from tests.db.conftest import snapshot

pytestmark = pytest.mark.db

SKIPPED = {1, 2, 4, 5, 6, 16, 26, 27, 30}       # no dry-run mode (they would write or call the web)
READ_ONLY = {3, 9, 21}                           # try a write; the read-only session blocks it (43 and 44 are in WRITE_DRYRUN_STEPS and roll back)
FAILED_WHY = {                                   # documented failures on the seed database
    7: "needs the live Solr API (blocked offline); recorded responses come in a later phase",
    29: "needs validate.soilvoc, created by skipped steps 26 and 27",
    31: "needs validate.soilvoc, created by skipped steps 26 and 27",
}
EXPECTED = {str(n): ("SKIPPED" if n in SKIPPED else "OK (read-only)" if n in READ_ONLY
                     else "FAILED (exit 1)" if n in FAILED_WHY else "OK") for n in range(1, 45)}
EXPECTED["34b"] = "OK"


_CACHE = {}


@pytest.fixture
def full_run(request):
    """The run takes about 15 seconds, so it happens once and every test reads the same result."""
    if "r" not in _CACHE:
        _CACHE["r"] = _do_run(request.getfixturevalue("seeded"), request.getfixturevalue("sandbox"),
                              request.getfixturevalue("offline_env"))
    return _CACHE["r"]


def _do_run(seeded, sandbox, offline_env):
    before = snapshot(seeded)
    r = subprocess.run([sys.executable, str(sandbox / "Pipeline/run_pipeline.py"), "--run", "--keep-going",
                        "--timeout", "120"], capture_output=True, text=True, cwd=sandbox, env=offline_env, timeout=900)
    report = next((sandbox / "Pipeline/logs").glob("report_*_dry.md")).read_text()
    rows = {m[1]: m[2].strip() for m in re.finditer(r"^\| (\w+) \| `[^`]+` \| ([^|]+) \|", report, re.M)}
    return dict(sandbox=sandbox, before=before, after=snapshot(seeded), report=report, rows=rows, rc=r.returncode)


def test_d1_to_d43_every_step_has_the_expected_status(full_run):
    got = full_run["rows"]
    assert set(got) == set(EXPECTED)
    wrong = {n: (EXPECTED[n], got[n]) for n in got if got[n] != EXPECTED[n]}
    assert not wrong, f"(expected, got): {wrong}"


def test_d44_d45_nothing_in_the_database_changed(full_run):
    b, a = full_run["before"], full_run["after"]
    assert a[0] == b[0], {k: (b[0][k], a[0][k]) for k in b[0] if a[0].get(k) != b[0][k]}   # row counts
    assert a[1] == b[1] and a[2] == b[2]                                                    # columns, indexes


def test_d46_d47_report_status_and_counts(full_run):
    sb = full_run["sandbox"]
    status = json.loads((sb / "Pipeline/logs/status.json").read_text())
    assert status["finished"] is True and status["done"] == 45      # 44 numbered steps + 34b
    m = re.search(r"Steps: (\d+) run or listed: \*\*(\d+) OK\*\*, (\d+) skipped, \*\*(\d+) failed", full_run["report"])
    total, ok, skipped, failed = map(int, m.groups())
    assert total == ok + skipped + failed == 45
    assert (skipped, failed) == (len(SKIPPED), len(FAILED_WHY)) and full_run["rc"] == 1   # exit 1 because of the documented failures
    assert "(session read-only)" in full_run["report"]


def test_seed_duplicates_are_found_exactly(full_run):
    """Step 14 on the seed: 5 R1 pairs and 5 R2 pairs are found; Zenodo series and Practice Abstracts are not."""
    groups = json.loads((full_run["sandbox"] / "data/detected_duplicates_for_review.json").read_text())
    rules = sorted(tuple(g["rules"]) for g in groups)
    assert len(groups) == 10
    assert rules.count(("R1 same DOI",)) == 5 and rules.count(("R2 same title, type and year",)) == 5
    text = json.dumps(groups)
    assert "zenodo.9" not in text and "practice-abstract" not in text


def test_real_repo_files_untouched(full_run):
    """The run happened in the sandbox: the real detected_duplicates file does not contain seed rows."""
    from tests.conftest import ROOT
    real = ROOT / "data" / "detected_duplicates_for_review.json"
    if real.exists():
        assert "Seed R1 pair" not in real.read_text(encoding="utf-8")


def test_d50_step_8_dry_run_is_fast_on_the_seed(full_run):
    m = re.search(r"^\| 8 \| `[^`]+` \| [^|]+ \| ([\d.]+)s", full_run["report"], re.M)
    assert m and float(m[1]) < 60


def test_x2_dry_run_without_read_only_session_still_writes_nothing(seeded, sandbox, offline_env):
    """The safety does not rest on MSP_READ_ONLY alone: with --no-read-only every step still leaves the database unchanged."""
    before = snapshot(seeded)
    r = subprocess.run([sys.executable, str(sandbox / "Pipeline/run_pipeline.py"), "--run", "--keep-going", "--no-read-only",
                        "--timeout", "120"], capture_output=True, text=True, cwd=sandbox, env=offline_env, timeout=900)
    assert "Traceback" not in r.stderr
    after = snapshot(seeded)
    assert after == before, {k: (before[0][k], after[0].get(k)) for k in before[0] if after[0].get(k) != before[0][k]}


def test_d49_limit_run_writes_to_limit_folder_and_leaves_full_output_alone(seeded, sandbox, offline_env):
    full = sandbox / "Augmentation/Backfill/output/dryrun/messy_cleanup_before_after.csv"
    r = subprocess.run([sys.executable, str(sandbox / "Pipeline/run_pipeline.py"), "--run", "--only", "34", "--limit", "50"],
                       capture_output=True, text=True, cwd=sandbox, env=offline_env, timeout=300)
    assert r.returncode == 0, r.stdout[-800:]
    assert (sandbox / "Augmentation/Backfill/output/dryrun/_limit_run/messy_cleanup_before_after.csv").exists()
    assert not full.exists() or full.stat().st_mtime < (sandbox / "Pipeline/logs/status.json").stat().st_mtime - 1
    log = next((sandbox / "Pipeline/logs").glob("run_*_dry.log")).read_text()
    assert "--limit 50" in log
