"""HF10 to HF14: a script that lost data must not end as a success (the cron run trusts the exit code)."""
import subprocess
import sys

import psycopg2
import pytest

from tests.db.test_cleaning_steps import q

pytestmark = pytest.mark.db


def run(sandbox, env, *args):
    r = subprocess.run([sys.executable, *args], capture_output=True, text=True, cwd=sandbox, env=env, timeout=120)
    return r.returncode, r.stdout + r.stderr


def ddl(pg, sql):
    conn = psycopg2.connect(**pg)
    conn.autocommit = True
    conn.cursor().execute(sql)
    conn.close()


def test_hf10_solr_repeated_http_error_fails_the_step(seeded, sandbox, offline_env, local_api):
    local_api.solr_docs = [{"_version_": i, "identifier": f"10.8888/s.{i}", "title": f"Record {i}",
                            "sources": ["openaire"]} for i in range(1, 5)]
    local_api.solr_fail_from = 2
    rc, out = run(sandbox, dict(offline_env, SOLR_SEARCH_URL=local_api.solr_url),
                  "Harvesting/Solar_API/harvest_solr_records.py", "--batch-size", "2")
    assert rc == 1, out[-1500:]
    assert "Solr answered HTTP 500 twice at offset 2: harvest incomplete, 2 of 4 records read" in out
    assert "HARVEST COMPLETED" not in out


@pytest.fixture
def poisoned_items(seeded):
    """Three harvest items of three sources; validate.records refuses the one titled 'Bad'."""
    ddl(seeded, """
        INSERT INTO harvest.items (identifier, identifiertype, uri, resultobject, resulttype, hash, source, itemtype, title)
        SELECT '10.7000/'||t, 'doi', 'https://doi.org/10.7000/'||t,
               json_build_object('@type','Dataset','name',t,'identifier','10.7000/'||t)::text,
               'schema.org', md5(t), 'src-'||t, 'Dataset', t FROM unnest(ARRAY['Aaa','Bad','Ccc']) t;
        ALTER TABLE validate.records ADD CONSTRAINT hf_no_bad CHECK (title <> 'Bad') NOT VALID;""")
    yield seeded
    ddl(seeded, "ALTER TABLE validate.records DROP CONSTRAINT hf_no_bad")


def test_hf11_harmonizer_exits_1_when_a_batch_failed_but_does_the_others(poisoned_items, sandbox, offline_env):
    rc, out = run(sandbox, offline_env, "Harmonize/harmonize_all_to_validate.py")
    assert rc == 1, out[-1500:]
    assert "1 batch(es) failed" in out.splitlines()[-1] and "src-Bad rows 1-1: CheckViolation" in out.splitlines()[-1]
    stored = {r[0] for r in q(poisoned_items, "SELECT title FROM validate.records WHERE title IN ('Aaa','Bad','Ccc')")}
    assert stored == {"Aaa", "Ccc"}


def test_hf12_one_bad_cordis_record_does_not_lose_the_others(seeded, sandbox, offline_env):
    code = """
import sys; sys.path.insert(0, 'Harvesting/CORDIS')
import harvest_cordis_project_metadata as h
P = lambda t: {'identification': {'title': t}}
print('stored', h.store_documents({'100001': P('One'), '100002': P('Bad'), '100003': P('Three')}))
"""
    ddl(seeded, "ALTER TABLE harvest.items ADD CONSTRAINT hf_no_bad CHECK (title <> 'Bad')")
    try:
        rc, out = run(sandbox, offline_env, "-c", code)
    finally:
        ddl(seeded, "ALTER TABLE harvest.items DROP CONSTRAINT hf_no_bad")
    assert rc == 0 and "stored 2" in out and "Error record 100002" in out, out[-1500:]
    assert {r[0] for r in q(seeded, "SELECT title FROM harvest.items WHERE source='CORDIS'")} == {"One", "Three"}


def test_hf13_db_helpers_raise(seeded, sandbox, offline_env):
    for call in ("dbQuery('SELECT * FROM harvest.nope')", "dbUQuery('SELECT * FROM harvest.nope')",
                 "insertSQL('harvest.nope', ['a'], (1,))"):
        rc, out = run(sandbox, offline_env, "-c", f"from common.database import *; {call}")
        assert rc == 1 and 'relation "harvest.nope" does not exist' in out, call


def test_hf14_a_harvest_with_no_result_is_a_failure(sandbox, offline_env):
    rc, out = run(sandbox, offline_env, "-c", "from common.utils import require_results as r; r(3, 'x'); r(0, 'rows')")
    assert rc == 1 and "Error: no rows." in out
