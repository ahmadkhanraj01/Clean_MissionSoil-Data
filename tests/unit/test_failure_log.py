"""FL1 to FL12: Pipeline/failure_log.py and the runner options for unattended (cron) runs. No database."""
import importlib.util
import os
import re
import signal
import sys
import time

import pytest

from tests.conftest import ROOT

pytestmark = pytest.mark.unit
CFG = {"dbname": "msp-kh-test", "host": "db.example.invalid", "port": "5432", "password": "s3cr3t/pass"}

TRACE = '''connecting
DB Error: relation "harvest.sources" does not exist
Traceback (most recent call last):
  File "x.py", line 3, in <module>
    len(None)
TypeError: object of type 'NoneType' has no len()
'''


@pytest.fixture(scope="module")
def fl():
    spec = importlib.util.spec_from_file_location("failure_log", ROOT / "Pipeline" / "failure_log.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ---- pure functions ---------------------------------------------------------------------------
def test_fl1_reason_is_the_exception_of_the_last_traceback(fl):
    assert fl.extract_reason(TRACE, 1) == "TypeError: object of type 'NoneType' has no len()"
    chained = TRACE + "\nDuring handling of the above exception, another exception occurred:\n\n" \
        "Traceback (most recent call last):\n  File \"y.py\", line 1, in <module>\nValueError: second\n"
    assert fl.extract_reason(chained, 1) == "ValueError: second"


def test_fl2_database_detail_is_kept_with_the_reason(fl):
    out = ("Traceback (most recent call last):\n  File \"x.py\", line 1, in <module>\n"
           "psycopg2.errors.UniqueViolation: duplicate key value\nDETAIL:  Key (id)=(1) already exists.\n")
    assert fl.extract_reason(out, 1) == \
        "psycopg2.errors.UniqueViolation: duplicate key value DETAIL:  Key (id)=(1) already exists."


def test_fl3_without_traceback_error_line_then_last_line(fl):
    assert fl.extract_reason("start\n[ERROR] DB connection failed: refused\nbye\n", 1) == \
        "[ERROR] DB connection failed: refused"
    assert fl.extract_reason("start\nrefusing to write to 'x'\n", 1) == "refusing to write to 'x'"
    assert "no output" in fl.extract_reason("", 3)


def test_fl4_an_error_reported_after_a_handled_traceback_wins(fl):
    out = TRACE + "carrying on\n2026-01-01 [ERROR] 2 batches failed\n"
    assert fl.extract_reason(out, 1).endswith("[ERROR] 2 batches failed")


def test_fl5_timeout_and_signal_have_their_own_reason(fl):
    assert "1800" in fl.extract_reason(TRACE, None, timeout=1800)
    killed = fl.extract_reason("working\n", -int(signal.SIGKILL))
    assert "SIGKILL" in killed and "memory" in killed


@pytest.mark.parametrize("line,hit", [
    ("2026-12-17 12:11:33 [ERROR] bad", True), ("Error on https://x: timeout", True),
    ("    Error on https://x: timeout", True), ("Error record 12: null", True),
    ("Error processing group 4: x", True), ("DB Error: relation missing", True),
    ("  [crossref] request failed: Timeout", True), ("CORDIS request error for https://x: y", True),
    ("| server_error | 0 | 0.0% |", False), ("Progress: 1/2", False), ("0 errors", False),
    ("Title: Error analysis of soil maps", False), ("[WARNING] retrying", False),
])
def test_fl6_error_lines(fl, line, hit):
    assert bool(fl.error_lines(line)) is hit


def test_fl7_secrets_are_masked(fl):
    env = {"MISTRAL_API_KEY": "abcdef123456", "DB_PASSWORD2": "otherpass"}
    mask = fl.secret_masker(CFG, env)
    out = mask("db.example.invalid s3cr3t/pass s3cr3t%2Fpass abcdef123456 otherpass ok")
    assert out == "<host> <secret> <secret> <secret> <secret> ok"
    assert fl.secret_masker({"host": None, "password": ""}, {})("a b") == "a b"


# ---- the runner --------------------------------------------------------------------------------
SCRIPTS = {
    "ok.py": "print('done')",
    "crash.py": "import os\nprint('DB Error: relation missing', flush=True)\nprint(os.environ.get('DB_PASSWORD','') , flush=True)\nlen(None)",
    "warn.py": "print('Error on https://a: timeout')\nprint('Error on https://b: timeout')\nprint('Done')",
    "kill.py": "import os, signal\nos.kill(os.getpid(), signal.SIGKILL)",
    "ro.py": "import sys\nprint('psycopg2.errors.ReadOnlySqlTransaction: cannot execute INSERT')\nsys.exit(1)",
    "stop.py": "import os, signal, time\nprint('working', flush=True)\ntime.sleep(1.5)\n"
               "os.kill(os.getppid(), signal.SIGINT)\ntime.sleep(60)",
    "parent.py": "import subprocess, sys, pathlib\n"
                 "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
                 "pathlib.Path('child.pid').write_text(str(p.pid))\np.wait()",
}


@pytest.fixture
def run(runner, monkeypatch, tmp_path):
    for name, code in SCRIPTS.items():
        (tmp_path / name).write_text(code)
    monkeypatch.setattr(runner, "_ROOT", tmp_path)
    monkeypatch.setattr(runner, "db_config", lambda *a, **k: dict(CFG))
    monkeypatch.setenv("DB_PASSWORD", CFG["password"])
    monkeypatch.delenv("MSP_READ_ONLY", raising=False)
    monkeypatch.delenv("PIPELINE_RESUME_CMD", raising=False)
    monkeypatch.setattr("builtins.input", lambda p="": pytest.fail("the runner asked for input"))

    def go(names, *argv):
        monkeypatch.setattr(runner, "STEPS", [(i, "clean", n, [], []) for i, n in enumerate(names, 1)])
        monkeypatch.setattr("sys.argv", ["run_pipeline.py", "--run", *argv])
        rc = runner.main()
        logs = tmp_path / "Pipeline" / "logs"
        report = next(logs.glob("report_*.md")).read_text()
        rows = {int(m[1]): m[2].strip() for m in re.finditer(r"^\| (\d+) \| `[^`]+` \| ([^|]+) \|", report, re.M)}
        return rc, rows, logs, report
    return go


LIVE = ("--live", "--confirm-db", "msp-kh-test")


def test_fl8_failed_step_gets_an_error_file_and_the_rest_is_not_run(run):
    rc, rows, logs, report = run(["ok.py", "crash.py", "ok.py"], *LIVE)
    assert rc == 1 and rows == {1: "OK", 2: "FAILED (exit 1)", 3: "NOT RUN"}
    folder = next(logs.glob("steps_*_live"))
    assert sorted(p.name for p in folder.iterdir()) == ["step01_ok.log", "step02_crash.ERROR.txt", "step02_crash.log"]
    err = (folder / "step02_crash.ERROR.txt").read_text()
    assert re.search(r"^REASON +TypeError: object of type 'NoneType' has no len\(\)$", err, re.M)
    assert re.search(r"^EARLIER +DB Error: relation missing$", err, re.M)
    assert re.search(r"^RESULT +FAILED \(exit 1\) after ", err, re.M)
    assert re.search(r"^RESUME .*--live .*--from-step 2", err, re.M) and "--from-step 2" in report
    assert "Traceback" in err and "LAST " in err
    assert (logs / "LAST_FAILURE.txt").read_text() == err
    for p in [*folder.iterdir(), *logs.glob("run_*.log")]:
        assert CFG["password"] not in p.read_text()


def test_fl8b_resume_command_of_the_wrapper(run, monkeypatch):
    monkeypatch.setenv("PIPELINE_RESUME_CMD", "deploy/run_weekly.sh")
    _, _, logs, _ = run(["crash.py"], *LIVE)
    assert re.search(r"^RESUME +deploy/run_weekly.sh --from-step 1$", (logs / "LAST_FAILURE.txt").read_text(), re.M)


def test_fl9_item_errors_are_counted_and_do_not_stop_the_run(run):
    rc, rows, logs, report = run(["warn.py", "ok.py"], *LIVE)
    assert rc == 0 and rows == {1: "OK (2 warnings)", 2: "OK"}
    assert "Error on https://a: timeout" in report
    assert not (logs / "LAST_FAILURE.txt").exists()


def test_fl10_killed_step_and_timeout(run, tmp_path):
    rc, rows, logs, _ = run(["kill.py"], *LIVE)
    assert rc == 1 and rows == {1: "FAILED (SIGKILL)"}
    assert "SIGKILL" in (logs / "LAST_FAILURE.txt").read_text()


def test_fl10b_timeout_also_kills_the_processes_the_step_started(run, tmp_path):
    rc, rows, logs, _ = run(["parent.py"], "--timeout", "2", *LIVE)
    assert rc == 1 and rows == {1: "TIMEOUT"}
    pid = int((tmp_path / "child.pid").read_text())
    for _ in range(50):
        try:
            state = open(f"/proc/{pid}/stat").read().rsplit(")", 1)[1].split()[0]
        except (FileNotFoundError, ProcessLookupError):
            return
        if state == "Z":
            return
        time.sleep(0.1)
    os.kill(pid, signal.SIGKILL)
    pytest.fail("the child of the timed-out step is still running")


def test_fl11_confirm_db_must_match(runner, monkeypatch, tmp_path, run, capsys):
    monkeypatch.setattr("sys.argv", ["run_pipeline.py", "--run", "--live", "--confirm-db", "msp-kh-stage"])
    assert runner.main() == 1
    assert "msp-kh-stage" in capsys.readouterr().out and not (tmp_path / "Pipeline").exists()


def test_fl12_from_and_to_step(runner, run, monkeypatch):
    assert run(["ok.py"] * 5, "--from-step", "2", "--to-step", "4")[1] == {2: "OK", 3: "OK", 4: "OK"}
    pick = lambda **k: [s[0] for s in runner.select_steps(ALL, **k)]
    ALL = [(n, "s", "x", [], []) for n in range(1, 48)]
    assert pick(to_step=45)[-1] == 45 and pick(to_step=35)[-1] == 35 and pick(from_step=36)[0] == 36
    monkeypatch.setattr("sys.argv", ["run_pipeline.py", "--run", "--from-step", "9", "--to-step", "3"])
    with pytest.raises(SystemExit):
        runner.main()


def test_fl13_read_only_error_in_a_live_run_is_a_failure(run):
    rc, rows, _, _ = run(["ro.py"], *LIVE)
    assert rc == 1 and rows == {1: "FAILED (exit 1)"}


def test_fl14_interrupted_run_stops_the_step_and_still_writes_the_report(run):
    rc, rows, logs, report = run(["stop.py", "ok.py"], "--keep-going", *LIVE)
    assert rc == 1 and rows == {1: "INTERRUPTED", 2: "NOT RUN"}
    assert "working" in next(logs.glob("steps_*/step01_stop.log")).read_text()
    assert "--from-step 1" in report
