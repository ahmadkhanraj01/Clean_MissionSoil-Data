"""Layer 1: static checks (S1 to S10). No database, no network."""
import ast
import json
import os
import py_compile
import re
import shutil
import subprocess
import sys

import pytest

from tests.conftest import CODE_DIRS, ROOT

pytestmark = pytest.mark.static
STAGES = {"harvest", "augment", "harmonize", "clean", "types", "soilvoc", "backfill", "spatial", "migrate"}


def _py_files():
    for d in CODE_DIRS:
        yield from (ROOT / d).rglob("*.py")


def test_s1_all_python_files_compile(tmp_path):
    bad = []
    for f in _py_files():
        try:
            py_compile.compile(str(f), cfile=str(tmp_path / "x.pyc"), doraise=True)
        except py_compile.PyCompileError as e:
            bad.append(f"{f.relative_to(ROOT)}: {e.msg.strip().splitlines()[-1]}")
    assert not bad, "\n".join(bad)


def test_s2_step_numbers_are_1_to_43_with_substep_34b(runner):
    nums = [s[0] for s in runner.STEPS]
    assert [n for n in nums if isinstance(n, int)] == list(range(1, 44))
    assert len(nums) == len(set(nums))
    assert nums.index("34b") == nums.index(34) + 1


def test_s3_every_step_script_exists(runner):
    missing = [s[2] for s in runner.STEPS if not (ROOT / s[2]).is_file()]
    assert not missing, missing


def test_s4_stages_are_known(runner):
    assert {s[1] for s in runner.STEPS} <= STAGES


def test_s5_limit_steps_have_limit_flag(runner):
    nums = {s[0] for s in runner.STEPS}
    assert runner.LIMIT_STEPS <= nums
    assert set(runner.EXPECTED) <= nums
    no_flag = [n for n in runner.LIMIT_STEPS
               if "--limit" not in (ROOT / next(s[2] for s in runner.STEPS if s[0] == n)).read_text(encoding="utf-8")]
    assert not no_flag, f"steps without --limit: {no_flag}"


def test_s6_step_scripts_import_names_resolve(runner):
    """Every top-level import of a step script is installed or is a repo module."""
    local = {p.stem for d in CODE_DIRS for p in (ROOT / d).rglob("*.py")} | set(CODE_DIRS)
    missing = set()
    for s in runner.STEPS:
        tree = ast.parse((ROOT / s[2]).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            names = ([a.name for a in node.names] if isinstance(node, ast.Import)
                     else [node.module] if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module else [])
            for n in names:
                top = n.split(".")[0]
                if top in sys.stdlib_module_names or top in local:
                    continue
                try:
                    __import__(top)
                except Exception:
                    missing.add(f"{top} (step {s[0]})")
    assert not missing, sorted(missing)


def _ranges(text):
    """{stage: (min, max)} from the `| stage | 12–15 |` table rows."""
    out = {}
    for m in re.finditer(r"^\|\s*(\w+)\s*\|\s*(\d+)(?:\s*[–-]\s*(\d+))?\s*\|", text, re.M):
        out[m.group(1)] = (int(m.group(2)), int(m.group(3) or m.group(2)))
    return out


@pytest.mark.parametrize("doc", ["README.md", "Pipeline/README.md"])
def test_s7_readme_stage_ranges_match_steps(runner, doc):
    want = {}
    for n, stage, *_ in runner.STEPS:
        if not isinstance(n, int):      # sub-steps (34b) stay inside their parent's range
            continue
        lo, hi = want.get(stage, (n, n))
        want[stage] = (min(lo, n), max(hi, n))
    got = {k: v for k, v in _ranges((ROOT / doc).read_text(encoding="utf-8")).items() if k in STAGES}
    assert got == want


def test_s8_dfd_has_every_step_and_script_parses():
    html = (ROOT / "pipeline_dfd.html").read_text(encoding="utf-8")
    nums = sorted(int(n) for n in re.findall(r"\{\s*n:\s*(\d+)\s*,", html))
    assert nums == list(range(0, 44)), nums
    assert re.search(r'\{\s*n:\s*"34b"\s*,', html), "DFD is missing sub-step 34b"
    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    scripts = re.findall(r"<script(?![^>]*src)[^>]*>(.*?)</script>", html, re.S)
    for i, js in enumerate(scripts):
        p = ROOT / f".dfd_check_{i}.js"
        p.write_text(js, encoding="utf-8")
        try:
            r = subprocess.run([node, "--check", str(p)], capture_output=True, text=True)
        finally:
            p.unlink()
        assert r.returncode == 0, r.stderr


def test_s9_no_secret_in_tracked_files():
    """Values from .env (password, host) must not appear in any file except .env itself."""
    env = ROOT / ".env"
    if not env.is_file():
        pytest.skip("no .env (CI): nothing to compare against")
    # Local development placeholders are not secrets and are expected in docs/CI files.
    placeholders = {"localhost", "127.0.0.1", "::1", "changeme", "postgres", "password", "secret"}
    secrets = set()
    for line in env.read_text(encoding="utf-8").splitlines():
        k, _, v = line.partition("=")
        v = v.strip().strip("'\"")
        if re.match(r"DB_(PASSWORD|HOST)\d*$", k.strip()) and len(v) >= 6 and v not in placeholders:
            secrets.add(v)
    skip_dirs = {".git", "__pycache__", ".venv", "venv", "logs", "data", "output", "_archive", "node_modules"}
    hits = []
    for dp, dn, fn in os.walk(ROOT):
        dn[:] = [d for d in dn if d not in skip_dirs]
        for f in fn:
            if f.startswith(".env") or f.endswith((".pyc", ".log")):
                continue
            p = os.path.join(dp, f)
            try:
                txt = open(p, encoding="utf-8", errors="ignore").read()
            except OSError:
                continue
            hits += [f"{os.path.relpath(p, ROOT)}" for s in secrets if s in txt]
    assert not hits, f"secret value found in: {sorted(set(hits))}"


def test_s10_requirements_importable():
    """The core libraries the pipeline needs import in this environment."""
    for mod in ["psycopg2", "tqdm", "pandas", "shapely", "ftfy"]:
        __import__(mod)
