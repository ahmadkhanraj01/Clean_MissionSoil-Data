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


@pytest.mark.parametrize("n,flag", [(20, "--outfile"), (35, "--out-prefix"), (36, "--out-prefix"), (40, "--out")])
def test_x8_limit_run_writes_to_a_separate_folder(runner, n, flag):
    base = [sys.executable, "script.py"] + (["--out-prefix", "full/messy_cleanup", "--force"] if n in (35, 36) else [])
    cmd = runner.limited_cmd(n, base, 50)
    assert cmd[cmd.index("--limit") + 1] == "50"
    target = cmd[cmd.index(flag) + 1]
    assert "_limit_run" in target
    assert "full/messy_cleanup" not in cmd


def test_x8_step_8_has_no_output_file_to_redirect(runner):
    cmd = runner.limited_cmd(8, ["py", "s.py"], 10)
    assert cmd == ["py", "s.py", "--limit", "10"]


def test_x11_step_36_runs_automatically_with_step_35(runner):
    nums = [str(s[0]) for s in runner.select_steps(runner.STEPS, only=["35"])]
    assert nums == ["35", "36"]


def test_x12_step_36_can_be_switched_off(runner):
    nums = [str(s[0]) for s in runner.select_steps(runner.STEPS, only=["35"], auto_36=False)]
    assert nums == ["35"]


def test_x13_full_run_keeps_exactly_one_36_after_35(runner):
    nums = [str(s[0]) for s in runner.select_steps(runner.STEPS)]
    assert nums.count("36") == 1
    assert nums[nums.index("35") + 1] == "36"


def test_x14_36_is_not_added_by_unrelated_selections(runner):
    assert [str(s[0]) for s in runner.select_steps(runner.STEPS, only=["37", "38"])] == ["37", "38"]
    assert "36" not in [str(s[0]) for s in runner.select_steps(runner.STEPS, stage="clean")]


def test_x15_step_45_runs_after_crossborder_and_before_the_migration(runner):
    nums = [s[0] for s in runner.STEPS]
    by_n = {s[0]: s for s in runner.STEPS}
    assert nums.index(44) < nums.index(45) < nums.index(46)
    assert by_n[44][1] == "spatial" and by_n[46][1] == "migrate"
    assert by_n[45][1] == "landclass" and by_n[45][2] == "Augmentation/LandClass/classify_land.py"
    assert by_n[45][3] == [] and by_n[45][4] == ["--commit"]          # dry run by default, --commit when live
    assert 45 not in runner.WRITE_DRYRUN_STEPS                       # its dry run only SELECTs


def test_x16_step_9_completes_dois_after_the_abstracts_and_before_harmonizing(runner):
    nums = [s[0] for s in runner.STEPS]
    by_n = {s[0]: s for s in runner.STEPS}
    assert nums.index(8) < nums.index(9) < nums.index(10)
    assert by_n[9][1] == "augment" and by_n[9][2] == "Augmentation/Enrichment/complete_doi_metadata.py"
    assert by_n[10][1] == by_n[11][1] == "harmonize"
    assert by_n[9][3] == [] and by_n[9][4] == ["--commit"]            # dry run by default, --commit when live
    assert 9 in runner.LIMIT_STEPS and 9 not in runner.WRITE_DRYRUN_STEPS
    assert runner.limited_cmd(9, ["py", "s.py"], 10) == ["py", "s.py", "--limit", "10"]   # no output file to move
