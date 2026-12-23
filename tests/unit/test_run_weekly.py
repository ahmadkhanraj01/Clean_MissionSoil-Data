"""CW1 to CW10, PF1 to PF3: deploy/run_weekly.sh against a temporary git remote with a stub runner, and deploy/preflight.py.
Nothing here touches this checkout, a real database or the network."""
import fcntl
import importlib.util
import os
import shutil
import subprocess
import sys

import pytest

from tests.conftest import ROOT

pytestmark = [pytest.mark.unit, pytest.mark.skipif(not (shutil.which("git") and shutil.which("flock")),
                                                   reason="needs git and flock")]
# Stands in for .venv/bin/python: records the call instead of installing anything.
PYTHON = f"""#!/bin/sh
echo "$@" >> "$CALLS"
echo "resume=$PIPELINE_RESUME_CMD" >> "$CALLS"
[ "$1" = "-m" ] && exit 0
exec {sys.executable} "$@"
"""
RUNNER = "import os, sys\nprint('stub runner VERSION')\nsys.exit(int(os.environ.get('STUB_RC', 0)))\n"
PREFLIGHT = "import os, sys\nif os.environ.get('STUB_PROBLEM'):\n    print('PROBLEM  no disk'); sys.exit(1)\nprint('Preflight: OK')\n"


def git(cwd, *args):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args], cwd=cwd, check=True,
                   capture_output=True)


@pytest.fixture
def server(tmp_path):
    """(origin repo, server checkout, call): `origin` plays GitHub."""
    origin, srv = tmp_path / "origin", tmp_path / "srv"
    for d in ("deploy", "Pipeline", "out"):
        (origin / d).mkdir(parents=True)
    shutil.copy(ROOT / "deploy/run_weekly.sh", origin / "deploy")
    (origin / "deploy/preflight.py").write_text(PREFLIGHT)
    (origin / "Pipeline/run_pipeline.py").write_text(RUNNER.replace("VERSION", "v1"))
    (origin / "requirements.txt").write_text("a\n")
    (origin / "out/report.csv").write_text("committed\n")
    (origin / ".gitignore").write_text(".env\ndata/\nPipeline/logs/\n")
    git(origin, "init", "-b", "production"); git(origin, "add", "."); git(origin, "commit", "-m", "one")
    git(tmp_path, "clone", str(origin), str(srv)); git(srv, "checkout", "--detach", "origin/production")
    python = tmp_path / "python"
    python.write_text(PYTHON); python.chmod(0o755)
    (srv / ".env").write_text('PIPELINE_DB="msp-kh-test"\nPIPELINE_AUTO_UPDATE=1\n')
    (srv / "data").mkdir(); (srv / "data/cache.json").write_text("cache")
    calls = tmp_path / "calls"

    def call(*args, **env):
        calls.write_text("")
        base = {k: v for k, v in os.environ.items() if not k.startswith("PIPELINE_")}
        r = subprocess.run([str(srv / "deploy/run_weekly.sh"), *args], capture_output=True, text=True, timeout=60,
                           env=dict(base, CALLS=str(calls), PIPELINE_PYTHON=str(python), **env))
        log = max((srv / "Pipeline/logs").glob("cron_*.log"), key=lambda p: p.stat().st_mtime_ns).read_text()
        return r, log, calls.read_text()
    return origin, srv, call


def new_version(origin, text="v2"):
    (origin / "Pipeline/run_pipeline.py").write_text(RUNNER.replace("VERSION", text))
    git(origin, "commit", "-am", text)


def test_cw1_live_run_updates_and_keeps_ignored_files(server):
    origin, srv, call = server
    new_version(origin)
    (srv / "out/report.csv").write_text("rewritten by a step\n")
    r, log, calls = call()
    assert r.returncode == 0, log
    assert "stub runner v2" in log and r.stdout == r.stderr == ""          # cron stays quiet on success
    assert "Pipeline/run_pipeline.py --run --from-step 1 --to-step 45 --live --confirm-db msp-kh-test" in calls
    assert "deploy/preflight.py --from-step 1" in calls
    assert (srv / "out/report.csv").read_text() == "committed\n"
    assert (srv / "data/cache.json").read_text() == "cache" and (srv / ".env").exists()


def test_cw2_dependencies_are_installed_only_when_they_changed(server):
    origin, srv, call = server
    assert "pip install" in call()[2] and "pip install" not in call()[2]
    (origin / "requirements.txt").write_text("b\n"); git(origin, "commit", "-am", "deps")
    assert "pip install" in call()[2]


def test_cw3_resume_does_not_update_the_code(server):
    origin, srv, call = server
    new_version(origin)
    (srv / "out/report.csv").write_text("written by step 29\n")
    r, log, calls = call("--from-step", "30")
    assert r.returncode == 0 and "stub runner v1" in log
    assert "--from-step 30 --to-step 45 --live" in calls and "resume=" + str(srv / "deploy/run_weekly.sh") in calls
    assert (srv / "out/report.csv").read_text() == "written by step 29\n"


def test_cw4_dry_run_is_never_live(server):
    _, _, call = server
    r, _, calls = call("--dry-run")
    assert r.returncode == 0 and "--keep-going" in calls and "--live" not in calls


def test_cw5_failed_pipeline_gives_a_non_zero_exit_and_one_mail_line(server):
    _, _, call = server
    r, log, _ = call(STUB_RC="1")
    assert r.returncode == 1 and "finished, exit code 1" in log
    assert "pipeline FAILED" in r.stderr and "LAST_FAILURE.txt" in r.stderr


def test_cw6_preflight_problem_stops_before_the_runner(server):
    _, srv, call = server
    r, log, calls = call(STUB_PROBLEM="1")
    assert r.returncode == 1 and "run_pipeline.py" not in calls
    assert "REASON   preflight: no disk" in (srv / "Pipeline/logs/LAST_FAILURE.txt").read_text()


def test_cw7_two_runs_never_overlap(server):
    _, srv, call = server
    call()
    with open(srv / "Pipeline/logs/.run.lock", "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        r, log, calls = call()
    assert r.returncode == 1 and "SKIPPED" in log and calls == ""


def test_cw8_never_discards_work_on_a_branch(server):
    """A developer checkout (on a branch) keeps its uncommitted edits, whatever .env says."""
    _, srv, call = server
    git(srv, "checkout", "-b", "main")
    (srv / "out/report.csv").write_text("my work\n")
    r, log, calls = call()
    assert r.returncode == 1 and "is on a branch" in log and "run_pipeline.py" not in calls
    (srv / ".env").write_text("PIPELINE_DB=msp-kh-test\n")                 # no opt-in: runs, no update
    assert call()[0].returncode == 0
    assert (srv / "out/report.csv").read_text() == "my work\n"


def test_cw9_unreachable_remote_and_missing_database_are_explained(server):
    origin, srv, call = server
    (srv / ".env").write_text("PIPELINE_AUTO_UPDATE=1\n")
    assert "PIPELINE_DB is not set" in call()[1]
    origin.rename(origin.with_name("gone"))
    assert "could not fetch 'production'" in call()[1]


def test_cw10_only_old_run_logs_are_deleted(server):
    _, srv, call = server
    call()
    logs = srv / "Pipeline/logs"
    (logs / "steps_old").mkdir()
    for name in ("run_old.log", "report_old.md", "keep.json"):
        (logs / name).write_text("x")
    for p in ("steps_old", "run_old.log", "report_old.md", "keep.json"):
        os.utime(logs / p, (0, 0))
    (logs / "run_new.log").write_text("x")
    call()
    left = {p.name for p in logs.iterdir()}
    assert {"keep.json", "run_new.log"} <= left and not {"steps_old", "run_old.log", "report_old.md"} & left


# ---- preflight ---------------------------------------------------------------------------------
@pytest.fixture(scope="module")
def pre():
    spec = importlib.util.spec_from_file_location("preflight", ROOT / "deploy" / "preflight.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


GOOD = {"PIPELINE_DB": "msp-kh-dev", "DB_NAME": "msp-kh-dev", "DB_NAME1": "msp-kh-dev", "DB_HOST1": "h", "DB_USER1": "u",
        "DB_PASSWORD1": "p", "MSP_ALLOW_NON_STAGE": "1", "MISTRAL_API_KEY": "k"}


@pytest.mark.parametrize("change,word", [
    ({"PIPELINE_DB": ""}, "PIPELINE_DB is not set"), ({"PIPELINE_DB": "msp-kh-stage"}, "make them agree"),
    ({"DB_HOST1": ""}, "DB_HOST1"), ({"DB_NAME1": "mydb"}, "two databases"),
    ({"MSP_ALLOW_NON_STAGE": ""}, "steps 27, 28 and 31"), ({"MSP_READ_ONLY": "1"}, "could not write"),
    ({"MISTRAL_API_KEY": ""}, "MISTRAL_API_KEY"),
])
def test_pf1_each_missing_setting_is_named(pre, change, word):
    assert pre.check_settings(GOOD, False) == []
    problems = pre.check_settings({**GOOD, **change}, False)
    assert len(problems) == 1 and word in problems[0]


def test_pf2_a_dry_run_needs_no_live_settings(pre):
    assert pre.check_settings({**GOOD, "MISTRAL_API_KEY": "", "MSP_ALLOW_NON_STAGE": ""}, True) == []


def test_pf3_unreachable_database_is_explained_without_secrets():
    env = dict(os.environ, DB_PASSWORD="topsecret1", DB_PASSWORD1="topsecret1", PIPELINE_DB="nodb",
               **{f"DB_{k}{s}": v for s in ("", "1") for k, v in
                  (("HOST", "127.0.0.1"), ("PORT", "9"), ("NAME", "nodb"), ("USER", "u"))})
    r = subprocess.run([sys.executable, str(ROOT / "deploy/preflight.py"), "--dry-run"], capture_output=True, text=True, env=env)
    assert r.returncode == 1 and "cannot connect to database 'nodb'" in r.stdout and "refused" in r.stdout
    assert "127.0.0.1" not in r.stdout and "topsecret1" not in r.stdout
