"""PA1 to PA3: `git pushall` lets only tested commits reach CodeCommit. Local bare repos, no network."""
import os
import subprocess

import pytest

from tests.conftest import ROOT

pytestmark = pytest.mark.unit


def git(cwd, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd, check=True,
                          capture_output=True, text=True).stdout.strip()


def head(repo, branch):
    out = git(repo, "for-each-ref", "--format=%(objectname)", f"refs/heads/{branch}")
    return out or None


@pytest.fixture
def repos(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    git(work, "init", "-b", "main")
    git(work, "commit", "--allow-empty", "-m", "one")
    for name in ("origin", "codecommit"):
        git(tmp_path, "init", "--bare", name)
        git(work, "remote", "add", name, str(tmp_path / name))

    def pushall():
        return subprocess.run([str(ROOT / "deploy/push_all.sh")], cwd=work, capture_output=True, text=True, timeout=30,
                              env={**os.environ, "PUSHALL_WAIT": "2", "PUSHALL_POLL": "1"})
    return work, tmp_path / "origin", tmp_path / "codecommit", pushall


def test_pa1_untested_commit_does_not_reach_codecommit(repos):
    work, origin, codecommit, pushall = repos
    git(work, "push", "origin", "main:production")          # an older commit passed
    git(work, "commit", "--allow-empty", "-m", "two")
    r = pushall()
    assert r.returncode == 1 and "NOT pushed to CodeCommit" in r.stderr
    assert head(origin, "main") == git(work, "rev-parse", "main")
    assert head(codecommit, "Ahmad") is None


def test_pa2_tested_commit_reaches_only_ahmad(repos):
    work, origin, codecommit, pushall = repos
    git(work, "push", "origin", "main:production")
    r = pushall()
    assert r.returncode == 0, r.stderr
    assert git(codecommit, "for-each-ref", "--format=%(refname:short)") == "Ahmad"
    assert head(codecommit, "Ahmad") == git(work, "rev-parse", "main")


def test_pa3_failed_github_push_stops_everything(repos):
    work, origin, codecommit, pushall = repos
    git(work, "push", "origin", "main:production")
    git(work, "remote", "set-url", "origin", str(origin) + "-missing")
    assert pushall().returncode != 0
    assert head(codecommit, "Ahmad") is None
