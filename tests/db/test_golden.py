"""G1 to G5: golden files for steps 14, 33, 34, 36 and 39 on the seed.

Each test runs the real step in the sandbox and compares its output file with a file under
``tests/golden/``. Run ``pytest --update-golden`` to accept new output; a mismatch prints a
unified diff. The seed rows are synthetic, so the files never contain real stage data.
"""
import json
import subprocess
import sys

import pytest

pytestmark = pytest.mark.db
DETECT = "Augmentation/Cleanning-Scripts/detect_duplicates.py"
BF = "Augmentation/Backfill"
OUT = f"{BF}/output"


def run(sandbox, env, script, *args):
    return subprocess.run([sys.executable, str(sandbox / script), *args], capture_output=True,
                          text=True, cwd=sandbox, env=env, timeout=300)


def rows(path):
    import csv
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def test_g1_step14_duplicate_groups(seeded, sandbox, offline_env, golden):
    r = run(sandbox, offline_env, DETECT)
    assert r.returncode == 0, r.stdout[-1000:] + r.stderr[-1000:]
    groups = json.loads((sandbox / "data/detected_duplicates_for_review.json").read_text())
    groups.sort(key=lambda g: str(g.get("group_id")))
    golden.json("step14_duplicates.json", groups)


def test_g2_step33_messy_scan(seeded, sandbox, offline_env, golden):
    r = run(sandbox, offline_env, f"{BF}/cleanup/find_messy.py", "--force")
    assert r.returncode == 0, r.stdout[-1000:] + r.stderr[-1000:]
    golden.csv("step33_messy_records.csv", rows(sandbox / OUT / "scan/messy_records.csv"))


def _dry_run(sandbox, env, tmp_path):
    prefix = tmp_path / "messy_cleanup"
    r = run(sandbox, env, f"{BF}/cleanup/dry_run.py", "--out-prefix", str(prefix), "--force")
    assert r.returncode == 0, r.stdout[-1000:] + r.stderr[-1000:]
    return prefix.with_name(prefix.name + "_before_after.csv")


def test_g3_step34_cleanup_diff(seeded, sandbox, offline_env, golden, tmp_path):
    flat = _dry_run(sandbox, offline_env, tmp_path)
    golden.csv("step34_before_after.csv", rows(flat))


def test_g4_step36_verify_summary(seeded, sandbox, offline_env, golden, tmp_path):
    flat = _dry_run(sandbox, offline_env, tmp_path)
    r = run(sandbox, offline_env, f"{BF}/cleanup/verify_diff.py", str(flat))
    assert r.returncode == 0, r.stdout[-1000:] + r.stderr[-1000:]
    golden.text("step36_verify.txt", r.stdout)


def test_g5_step39_url_preview(seeded, sandbox, offline_env, golden):
    r = run(sandbox, offline_env, f"{BF}/url/build_url_column.py")
    assert r.returncode == 0, r.stdout[-1000:] + r.stderr[-1000:]
    golden.csv("step39_url_preview.csv", rows(sandbox / OUT / "url/url_preview.csv"))
