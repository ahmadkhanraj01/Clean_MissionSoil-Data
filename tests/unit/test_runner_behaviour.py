"""RP2 to RP8: how the runner treats a step's result. Uses tiny fake step scripts, no database."""
import json
import re

import pytest

pytestmark = pytest.mark.unit
CFG = {"dbname": "msp-kh-test", "host": "db.example.invalid", "port": "5432"}

SCRIPTS = {
    "ok.py": "print('Progress: 5/10')\nprint('done')",
    "fail.py": "import sys\nprint('Traceback: boom')\nsys.exit(1)",
    "ro.py": "import sys\nprint('psycopg2.errors.ReadOnlySqlTransaction: cannot execute INSERT')\nsys.exit(1)",
    "slow.py": "import time\ntime.sleep(30)",
    "host.py": "print('connecting to db.example.invalid now')",
}


@pytest.fixture
def run(runner, monkeypatch, tmp_path):
    for name, code in SCRIPTS.items():
        (tmp_path / name).write_text(code)
    monkeypatch.setattr(runner, "_ROOT", tmp_path)
    monkeypatch.setattr(runner, "db_config", lambda *a, **k: dict(CFG))

    def go(steps, *argv):
        monkeypatch.setattr(runner, "STEPS", steps)
        monkeypatch.setattr("sys.argv", ["run_pipeline.py", "--run", *argv])
        rc = runner.main()
        logs = tmp_path / "Pipeline" / "logs"
        report = max(logs.glob("report_*.md"), key=lambda p: p.stat().st_mtime_ns).read_text()
        rows = {int(m[1]): m[2].strip() for m in re.finditer(r"^\| (\d+) \| `[^`]+` \| ([^|]+) \|", report, re.M)}
        return rc, rows, logs
    return go


def test_rp2_step_without_dry_mode_is_skipped_in_dry_run_and_runs_live(run, monkeypatch):
    steps = [(1, "harvest", "ok.py", None, []), (2, "clean", "ok.py", [], [])]
    rc, rows, _ = run(steps)
    assert rows == {1: "SKIPPED", 2: "OK"} and rc == 0


def test_rp2b_live_runs_the_step(run, monkeypatch):
    monkeypatch.setattr("builtins.input", lambda p="": CFG["dbname"])
    rc, rows, _ = run([(1, "harvest", "ok.py", None, [])], "--live")
    assert rows == {1: "OK"}


def test_rp3_failure_stops_the_run_unless_keep_going(run):
    steps = [(1, "clean", "fail.py", [], []), (2, "clean", "ok.py", [], [])]
    rc, rows, _ = run(steps)
    assert rows == {1: "FAILED (exit 1)", 2: "NOT RUN"} and rc == 1


def test_rp3b_keep_going_continues(run):
    steps = [(1, "clean", "fail.py", [], []), (2, "clean", "ok.py", [], [])]
    rc, rows, _ = run(steps, "--keep-going")
    assert rows == {1: "FAILED (exit 1)", 2: "OK"} and rc == 1


def test_rp4_read_only_error_is_reported_as_ok_read_only(run):
    rc, rows, _ = run([(1, "clean", "ro.py", [], [])])
    assert rows == {1: "OK (read-only)"} and rc == 0


def test_rp5_database_host_is_masked_in_the_log(run):
    _, _, logs = run([(1, "clean", "host.py", [], [])])
    text = next(logs.glob("run_*.log")).read_text()
    assert "db.example.invalid" not in text and "<host>" in text


def test_rp6_timeout_kills_the_step(run):
    rc, rows, _ = run([(1, "clean", "slow.py", [], [])], "--timeout", "2")
    assert rows == {1: "TIMEOUT"} and rc == 1


def test_rp7_only_and_stage_select_in_run_order(run):
    steps = [(1, "harvest", "ok.py", [], []), (2, "clean", "ok.py", [], []), (3, "clean", "ok.py", [], [])]
    assert list(run(steps, "--only", "3", "1")[1]) == [1, 3]
    assert list(run(steps, "--stage", "clean")[1]) == [2, 3]


def test_rp8_status_json_is_valid_and_final(run):
    _, _, logs = run([(1, "clean", "ok.py", [], []), (2, "clean", "ok.py", [], [])])
    s = json.loads((logs / "status.json").read_text())
    assert s["finished"] is True and s["done"] == 2 and s["total"] == 2 and s["current"] is None
    assert [x["status"] for x in s["steps"]] == ["OK", "OK"]
