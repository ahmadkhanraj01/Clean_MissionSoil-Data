"""RP1, X3, X4: Pipeline/run_pipeline.py progress parsing and the --live confirmation. No database."""
import builtins
import sys

import pytest

pytestmark = pytest.mark.unit
CFG = {"dbname": "msp-kh-test", "host": "db.example.invalid", "port": "5432"}


@pytest.mark.parametrize("line,want", [
    ("Progress: 300/1000", (300, 1000)),
    ("2026-12-02 INFO Progress: 600/27,356 (2.2%)", (600, 27356)),
    ("[3/10] step", (3, 10)),
    (" 50%|#####| 5/10 [00:01<00:01]", (5, 10)),
    ("nothing here", None),
    ("Progress: 0/0", None),
])
def test_rp1_parse_progress(runner, line, want):
    assert runner.parse_progress(line) == want


def _setup(runner, monkeypatch, tmp_path, typed, argv):
    prompts = []
    monkeypatch.setattr(runner, "db_config", lambda *a, **k: dict(CFG))
    monkeypatch.setattr(runner, "_ROOT", tmp_path)          # logs and status.json go to tmp, not the repo
    monkeypatch.setattr(builtins, "input", lambda p="": prompts.append(p) or typed)
    monkeypatch.setattr("sys.argv", ["run_pipeline.py"] + argv)
    ran = []
    monkeypatch.setattr(runner.subprocess, "Popen", lambda *a, **k: ran.append(a) or (_ for _ in ()).throw(AssertionError("a step started")))
    return prompts, ran


def test_x3_live_with_wrong_database_name_is_cancelled(runner, monkeypatch, tmp_path, capsys):
    prompts, ran = _setup(runner, monkeypatch, tmp_path, "msp-kh-stage", ["--run", "--live"])
    assert runner.main() == 1
    assert "Cancelled." in capsys.readouterr().out
    assert len(prompts) == 1 and ran == []
    assert not (tmp_path / "Pipeline").exists()             # nothing was started, no log written


def test_x4_live_with_right_name_asks_exactly_once(runner, monkeypatch, tmp_path):
    prompts, ran = _setup(runner, monkeypatch, tmp_path, "msp-kh-test", ["--run", "--live", "--only", "99"])
    assert runner.main() == 0                               # --only 99 selects no step, so nothing runs
    assert len(prompts) == 1 and "msp-kh-test" in prompts[0] and ran == []


def test_list_mode_never_prompts_or_runs(runner, monkeypatch, tmp_path):
    prompts, ran = _setup(runner, monkeypatch, tmp_path, "", [])
    assert runner.main() == 0 and prompts == [] and ran == []


@pytest.mark.parametrize("n,flag", [(19, "--outfile"), (34, "--out-prefix"), (38, "--out")])
def test_x8_limit_run_writes_to_a_separate_folder(runner, n, flag):
    base = [sys.executable, "script.py"] + (["--out-prefix", "full/messy_cleanup", "--force"] if n == 34 else [])
    cmd = runner.limited_cmd(n, base, 50)
    assert cmd[cmd.index("--limit") + 1] == "50"
    target = cmd[cmd.index(flag) + 1]
    assert "_limit_run" in target
    assert "full/messy_cleanup" not in cmd


def test_x8_step_8_has_no_output_file_to_redirect(runner):
    cmd = runner.limited_cmd(8, ["py", "s.py"], 10)
    assert cmd == ["py", "s.py", "--limit", "10"]


def test_x11_step_34b_runs_automatically_with_step_34(runner):
    nums = [str(s[0]) for s in runner.select_steps(runner.STEPS, only=["34"])]
    assert nums == ["34", "34b"]
    assert nums[-1] == "34b"


def test_x12_step_34b_can_be_switched_off(runner):
    nums = [str(s[0]) for s in runner.select_steps(runner.STEPS, only=["34"], auto_34b=False)]
    assert nums == ["34"]


def test_x13_full_run_keeps_exactly_one_34b_after_34(runner):
    nums = [str(s[0]) for s in runner.select_steps(runner.STEPS)]
    assert nums.count("34b") == 1
    assert nums[nums.index("34") + 1] == "34b"


def test_x14_34b_is_not_added_by_unrelated_selections(runner):
    assert "34b" not in [str(s[0]) for s in runner.select_steps(runner.STEPS, only=["35", "36"])]
    assert "34b" not in [str(s[0]) for s in runner.select_steps(runner.STEPS, stage="clean")]
