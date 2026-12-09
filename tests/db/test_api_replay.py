"""API1 to API4: recorded API replies replayed from a local server against the throwaway database.

The Solr test is end to end: the real harvest_solr_records.py runs in a sandbox copy of the
repo, writes to the disposable PostgreSQL, and its log counts are checked. The Crossref/DataCite
tests use the same idea for the URLs of steps 8 and 19. No real data and no live API is used.
"""
import subprocess
import sys

import pytest

from tests.db.test_cleaning_steps import q

pytestmark = pytest.mark.db

SOLR = "Harvesting/Solar_API/harvest_solr_records.py"
ENRICH = "Augmentation/Enrichment/enrich_missing_abstracts.py"


def run(sandbox, env, script, *args):
    return subprocess.run([sys.executable, str(sandbox / script), *args], capture_output=True,
                          text=True, cwd=sandbox, env=env, timeout=300)


def solr_docs():
    """Five synthetic documents: 3 new, 1 already in harvest.items, 1 already in validate.records."""
    return [
        {"_version_": 1, "identifier": "https://doi.org/10.8888/seed.new.1", "title": "Synthetic new soil record one",
         "abstract": "Synthetic abstract one", "type": "Dataset", "sources": ["openaire"], "date_publication": "2020-01-01"},
        {"_version_": 2, "identifier": "10.9999/seed.noabs", "title": "Seed item without abstract",
         "type": "Publication", "sources": ["seed"], "date_publication": "2019-01-01"},
        {"_version_": 3, "identifier": "https://doi.org/10.7777/SEED.URL", "title": "Record already in validate",
         "type": "Dataset", "sources": ["openaire"], "date_publication": "2018-01-01"},
        {"_version_": 4, "identifier": "10.8888/seed.new.2", "title": "Synthetic new soil record two",
         "abstract": "Synthetic abstract two", "type": "Dataset", "sources": ["zenodo"], "date_publication": "2021-01-01"},
        {"_version_": 5, "identifier": "10.8888/seed.new.3", "title": "Synthetic new soil record three",
         "abstract": "Synthetic abstract three", "type": "Software", "sources": ["cordis"], "date_publication": "2022-01-01"},
    ]


def test_api1_solr_only_new_writes_new_and_skips_known(seeded, sandbox, offline_env, local_api):
    local_api.solr_docs = solr_docs()
    env = dict(offline_env, SOLR_SEARCH_URL=local_api.solr_url)

    before = q(seeded, "SELECT count(*) FROM harvest.items")[0][0]
    r = run(sandbox, env, SOLR, "--only-new", "--batch-size", "2")
    out = r.stdout + r.stderr
    assert r.returncode == 0, out[-2000:]

    assert q(seeded, "SELECT count(*) FROM harvest.items")[0][0] == before + 3
    stored = {row[0] for row in q(seeded, "SELECT identifier FROM harvest.items WHERE source <> 'seed'")}
    assert stored == {"10.8888/seed.new.1", "10.8888/seed.new.2", "10.8888/seed.new.3"}

    # counts in the log: 5 processed, 1 skipped by hash, 1 by validate.records, 3 written
    assert "Total records processed: 5" in out
    assert "already in harvest.items (skipped)        : 1" in out
    assert "already in validate.records (skipped)   : 1" in out
    assert "NEW records written  : 3" in out


def test_api2_solr_only_new_dry_run_counts_but_writes_nothing(seeded, sandbox, offline_env, local_api):
    local_api.solr_docs = solr_docs()
    env = dict(offline_env, SOLR_SEARCH_URL=local_api.solr_url)
    before = q(seeded, "SELECT hash FROM harvest.items ORDER BY 1")

    r = run(sandbox, env, SOLR, "--only-new", "--dry-run")
    out = r.stdout + r.stderr
    assert r.returncode == 0, out[-2000:]
    assert q(seeded, "SELECT hash FROM harvest.items ORDER BY 1") == before
    assert "NEW records that would be written  : 3" in out


def test_api3_step_8_uses_recorded_crossref_reply(seeded, sandbox, offline_env, local_api):
    doi = "10.9999/seed.noabs"
    local_api.crossref[doi] = {"status": 200, "body": {"message": {"abstract": "<jats:p>Recorded abstract</jats:p>"}}}
    env = dict(offline_env, CROSSREF_API=local_api.crossref_template,
               DATACITE_API=local_api.datacite_template, OPENALEX_API=local_api.openalex_template)

    r = run(sandbox, env, ENRICH, "--workers", "1")
    out = r.stdout + r.stderr
    assert r.returncode == 0, out[-2000:]
    result = q(seeded, "SELECT resultobject FROM harvest.items WHERE identifier = %s", doi)[0][0]
    assert "Recorded abstract" in result
    assert "from Crossref               : 1" in out


def test_api4_step_19_uses_recorded_registry_replies(sandbox, offline_env, local_api, tmp_path):
    doi = "10.8888/type.test"
    local_api.crossref[doi] = {"status": 200, "body": {"message": {"type": "journal-article"}}}
    inp = tmp_path / "in.csv"
    inp.write_text("identifier,msp_type,ogc_type\nhttps://doi.org/10.8888/type.test,Journal Article,Dataset\n")
    env = dict(offline_env, CROSSREF_API=local_api.crossref_template,
               DATACITE_API=local_api.datacite_template)
    r = subprocess.run([sys.executable, str(sandbox / "Augmentation/Resource_Types/resolve_types_from_doi_registries.py"),
                        "--infile", str(inp), "--outfile", str(tmp_path / "out.csv"),
                        "--cache", str(tmp_path / "cache.json"), "--workers", "1"],
                       capture_output=True, text=True, cwd=sandbox, env=env, timeout=120)
    assert r.returncode == 0, r.stdout[-1000:] + r.stderr[-1000:]
    text = (tmp_path / "out.csv").read_text()
    assert "msp" in text and "journal-article" in text
