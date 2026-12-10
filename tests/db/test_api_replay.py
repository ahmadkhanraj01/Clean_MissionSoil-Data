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


def enrich_env(offline_env, local_api):
    """Step 8 pointed at the local replay server (single-DOI and list endpoints), no retry waits."""
    return dict(offline_env, CROSSREF_API=local_api.crossref_template, DATACITE_API=local_api.datacite_template,
                OPENALEX_API=local_api.openalex_template, CROSSREF_WORKS_API=local_api.crossref_works_url,
                OPENALEX_WORKS_API=local_api.openalex_works_url,
                DATACITE_WORKS_API=local_api.datacite_works_url, ENRICH_RETRY_BACKOFF="0",
                ENRICH_PACE="0")


def registry_calls(local_api):
    return [p for _, p, _ in local_api.requests
            if p.startswith(("/crossref", "/datacite", "/openalex"))]


@pytest.mark.parametrize("mode", [[], ["--no-batch"]], ids=["batch", "per-doi"])
def test_api3_step_8_uses_recorded_crossref_reply(seeded, sandbox, offline_env, local_api, tmp_path, mode):
    doi = "10.9999/seed.noabs"
    local_api.crossref[doi] = {"status": 200, "body": {"message": {"abstract": "<jats:p>Recorded abstract</jats:p>"}}}
    env = enrich_env(offline_env, local_api)

    r = run(sandbox, env, ENRICH, "--workers", "1", "--cache", str(tmp_path / "cache.json"), *mode)
    out = r.stdout + r.stderr
    assert r.returncode == 0, out[-2000:]
    result = q(seeded, "SELECT resultobject FROM harvest.items WHERE identifier = %s", doi)[0][0]
    assert "Recorded abstract" in result
    assert "from Crossref               : 1" in out
    # Crossref holds the DOI, so DataCite is never asked
    assert not any(p.startswith("/datacite") for p in registry_calls(local_api))


def test_api5_step_8_caches_a_definite_miss(seeded, sandbox, offline_env, local_api, tmp_path):
    """No registry has the DOI: the first run caches it, the second asks no registry at all."""
    env = enrich_env(offline_env, local_api)
    cache = tmp_path / "cache.json"

    r = run(sandbox, env, ENRICH, "--dry-run", "--cache", str(cache))
    out = r.stdout + r.stderr
    assert r.returncode == 0, out[-2000:]
    assert "Not found in any registry   : 1" in out
    assert "10.9999/seed.noabs" in cache.read_text()
    assert registry_calls(local_api)                     # first run asked

    local_api.requests.clear()
    r = run(sandbox, env, ENRICH, "--dry-run", "--cache", str(cache))
    out = r.stdout + r.stderr
    assert r.returncode == 0, out[-2000:]
    assert "Skipped (cached miss)       : 1" in out
    assert registry_calls(local_api) == []              # second run asked nobody

    r = run(sandbox, env, ENRICH, "--dry-run", "--cache", str(cache), "--ignore-cache")
    assert r.returncode == 0 and registry_calls(local_api)


def test_api6_step_8_retries_429_and_never_caches_it(seeded, sandbox, offline_env, local_api, tmp_path):
    doi = "10.9999/seed.noabs"
    local_api.crossref[doi] = {"status": 429, "body": {}}
    env = enrich_env(offline_env, local_api)
    cache = tmp_path / "cache.json"

    r = run(sandbox, env, ENRICH, "--dry-run", "--cache", str(cache))
    out = r.stdout + r.stderr
    assert r.returncode == 0, out[-2000:]
    assert "Lookup errors (not cached)  : 1" in out
    assert doi not in (cache.read_text() if cache.exists() else "")
    crossref_calls = [p for p in registry_calls(local_api) if p.startswith("/crossref")]
    assert len(crossref_calls) > 2                       # list request + retries, then one-by-one + retries


def test_api7_step_8_openalex_list_reply(seeded, sandbox, offline_env, local_api, tmp_path):
    doi = "10.9999/seed.noabs"
    local_api.openalex[doi] = {"status": 200, "body": {"abstract_inverted_index": {"Soil": [0], "matters": [1]}}}
    env = enrich_env(offline_env, local_api)

    r = run(sandbox, env, ENRICH, "--cache", str(tmp_path / "cache.json"))
    out = r.stdout + r.stderr
    assert r.returncode == 0, out[-2000:]
    assert "Soil matters" in q(seeded, "SELECT resultobject FROM harvest.items WHERE identifier = %s", doi)[0][0]
    assert "from OpenAlex               : 1" in out
    assert any(p.startswith("/openalex-works") for p in registry_calls(local_api))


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
