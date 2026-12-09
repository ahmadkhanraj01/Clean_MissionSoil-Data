"""N1 to N3: live API checks for the nightly workflow.

These tests call public APIs, so they are skipped unless ``RUN_NIGHTLY=1`` is set
(the nightly workflow sets it). A normal pull-request run never makes a network call.
No stage or dev database is ever contacted: N3 only runs against a restored copy
whose URL you pass in ``NIGHTLY_RESTORED_DATABASE_URL``.
"""
import os
import re
import subprocess
import sys
from urllib.parse import urlparse

import pytest
import requests

from tests.conftest import ROOT

pytestmark = [
    pytest.mark.nightly,
    pytest.mark.skipif(os.environ.get("RUN_NIGHTLY") != "1",
                       reason="live API check: set RUN_NIGHTLY=1 (nightly workflow)"),
]

UA = {"User-Agent": "MSP-KH-tests/1.0 (nightly)"}
CROSSREF_DOI = "10.5194/soil-7-1-2021"


def test_n1_solr_answers_and_has_records():
    url = os.environ.get("SOLR_SEARCH_URL", "https://catalogue.soilwise-he.eu/search-api/solr/search")
    r = requests.post(url, json={"query": "*:*", "limit": 1}, headers=UA, timeout=60)
    assert r.status_code == 200, r.text[:500]
    body = r.json()
    assert body["response"]["numFound"] > 0
    assert isinstance(body["response"]["docs"], list)


def test_n2_crossref_datacite_and_openaire_answer():
    # Crossref: the shape enrich_missing_abstracts.py reads.
    r = requests.get(f"https://api.crossref.org/works/{CROSSREF_DOI}", headers=UA, timeout=60)
    assert r.status_code == 200, r.text[:500]
    assert r.json()["message"]["type"]

    # DataCite: a search answer with one DOI, then that DOI's own record.
    r = requests.get("https://api.datacite.org/dois", params={"query": "soil", "page[size]": 1},
                     headers=UA, timeout=60)
    assert r.status_code == 200, r.text[:500]
    data = r.json()["data"]
    assert data and data[0]["id"]
    r = requests.get(f"https://api.datacite.org/dois/{data[0]['id']}", headers=UA, timeout=60)
    assert r.status_code == 200 and r.json()["data"]["id"] == data[0]["id"]

    # OpenAIRE: the public search endpoint, queried by the same DOI, returns a parseable answer.
    r = requests.get("https://api.openaire.eu/search/publications",
                     params={"doi": CROSSREF_DOI, "format": "json", "size": 1}, headers=UA, timeout=60)
    assert r.status_code == 200, r.text[:500]
    assert "response" in r.json()


def test_n3_full_dry_run_on_a_restored_copy(tmp_path):
    url = os.environ.get("NIGHTLY_RESTORED_DATABASE_URL")
    if not url:
        pytest.skip("set NIGHTLY_RESTORED_DATABASE_URL to a restored copy (never the stage database)")
    u = urlparse(url)
    env = dict(os.environ)
    for key, value in (("DB_HOST", u.hostname), ("DB_PORT", str(u.port or 5432)),
                       ("DB_NAME", u.path.lstrip("/")), ("DB_USER", u.username),
                       ("DB_PASSWORD", u.password or "x")):
        env[key] = value
        env[key + "1"] = value
    env["DB_SCHEMA"] = env["DB_SCHEMA1"] = "validate"
    env.pop("MSP_READ_ONLY", None)

    sandbox = tmp_path / "repo"
    import shutil
    shutil.copytree(ROOT, sandbox, ignore=shutil.ignore_patterns(
        "logs", "_archive", ".git", "__pycache__", "tests", ".github", ".claude", ".env"))

    r = subprocess.run([sys.executable, str(sandbox / "Pipeline/run_pipeline.py"), "--run", "--keep-going",
                        "--timeout", "600"], capture_output=True, text=True, cwd=sandbox, env=env, timeout=7200)
    report = next((sandbox / "Pipeline/logs").glob("report_*_dry.md")).read_text()
    rows = {int(m[1]): m[2].strip() for m in re.finditer(r"^\| (\d+) \| `[^`]+` \| ([^|]+) \|", report, re.M)}
    assert sorted(rows) == list(range(1, 44))
    # 7 is the live Solr step; 29 and 31 need validate.soilvoc, which the skipped 26/27 create.
    failed = {n for n, status in rows.items() if status.startswith("FAILED")}
    assert failed <= {7, 29, 31}, failed
