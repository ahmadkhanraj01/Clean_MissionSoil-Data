"""DC30 to DC32: Augmentation/Enrichment/fill_validate_from_doi_completer.py on the throwaway database.

Brings step 9's added date and authors into an already cleaned validate without re-harmonizing:
only empty dates are set, authors are linked (existing persons reused), nothing else changes,
and --undo reverses the commit. Synthetic rows only.
"""
import json
import re
import subprocess
import sys

import psycopg2
import pytest

from tests.conftest import ROOT

pytestmark = pytest.mark.db

SCRIPT = ROOT / "Augmentation" / "Enrichment" / "fill_validate_from_doi_completer.py"
R = {k: f"50000000-0000-0000-0000-00000000000{i}" for i, k in enumerate(["nodate", "hasdate", "other"], start=1)}
OLD_PERSON = "51000000-0000-0000-0000-000000000001"


def meta(*fields):
    return json.dumps({"doi": "x", "sources": dict({f: "crossref" for f in fields}, publisher="crossref"),
                       "publisher": "Zenodo"})


@pytest.fixture
def filled_db(pg):
    conn = psycopg2.connect(**pg)
    conn.autocommit = True
    cur = conn.cursor()
    cur.execute("TRUNCATE harvest.items, validate.records, validate.persons CASCADE")
    for key, date in (("nodate", None), ("hasdate", "2001-01-01"), ("other", None)):
        cur.execute("""INSERT INTO validate.records (id, identifier, title, abstract, resource_type, language,
                       publication_date, raw_metadata, approval_status)
                       VALUES (%s, %s, 'Cleaned title', '', 'Dataset', 'English', %s, '{}', 'approved')""",
                    (R[key], "10.7100/" + key, date))
    cur.execute("INSERT INTO validate.persons (id, name) VALUES (%s, 'Smith, Ann')", (OLD_PERSON,))
    items = [
        ("10.7100/nodate", {"identifier": "10.7100/nodate", "name": "Raw title", "datePublished": "2019-04-02",
                            "author": [{"@type": "Person", "name": "smith, ann"}, {"@type": "Person", "name": "Jones, Bo"}]},
         meta("datePublished", "author")),
        ("10.7100/hasdate", {"identifier": "10.7100/hasdate", "name": "Raw", "datePublished": "2019"}, meta("datePublished")),
        ("10.7100/other", {"identifier": "10.7100/other", "name": "Raw"}, None),                  # not completed
        ("10.7100/gone", {"identifier": "10.7100/gone", "datePublished": "2020"}, meta("datePublished")),  # no record
    ]
    for ident, obj, m in items:
        cur.execute("""INSERT INTO harvest.items (identifier, identifiertype, resultobject, resulttype, hash, source, doimetadata)
                       VALUES (%s, 'doi', %s, 'schema.org', md5(%s), 'dctest', %s)""", (ident, json.dumps(obj), ident, m))
    conn.close()
    yield pg
    conn = psycopg2.connect(**pg)
    conn.autocommit = True
    conn.cursor().execute("TRUNCATE harvest.items, validate.records, validate.persons CASCADE")
    conn.close()


def state(pg):
    conn = psycopg2.connect(**pg)
    conn.autocommit = True
    cur = conn.cursor()
    cur.execute("SELECT identifier, title, language, publication_date::date::text, resource_creation_date::date::text "
                "FROM validate.records ORDER BY 1")
    recs = cur.fetchall()
    cur.execute("""SELECT r.identifier, p.name FROM validate.record_person rp JOIN validate.records r ON r.id = rp.record_id
                   JOIN validate.persons p ON p.id = rp.person_id ORDER BY 1, 2""")
    links = cur.fetchall()
    cur.execute("SELECT count(*) FROM validate.persons")
    n_persons = cur.fetchone()[0]
    conn.close()
    return recs, links, n_persons


def run(env, tmp_path, *args):
    return subprocess.run([sys.executable, str(SCRIPT), "--backup-dir", str(tmp_path), *args], capture_output=True,
                          text=True, cwd=ROOT, env=env, timeout=120)


def test_dc30_dry_run_changes_nothing(filled_db, pg_env, tmp_path):
    before = state(filled_db)
    r = run(dict(pg_env, MSP_READ_ONLY="1"), tmp_path)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "DRY RUN" in r.stdout and state(filled_db) == before
    assert re.search(r"no validate record \(e.g. removed by dedup\)\s+1\n", r.stdout)


def test_dc31_commit_fills_only_empty_dates_and_links_authors(filled_db, pg_env, tmp_path):
    r = run(pg_env, tmp_path, "--commit")
    assert r.returncode == 0, r.stdout + r.stderr
    recs, links, n_persons = state(filled_db)
    assert recs == [
        ("10.7100/hasdate", "Cleaned title", "English", "2001-01-01", "2019-01-01"),   # its date is kept
        ("10.7100/nodate", "Cleaned title", "English", "2019-04-02", "2019-04-02"),    # title, language untouched
        ("10.7100/other", "Cleaned title", "English", None, None),
    ]
    assert links == [("10.7100/nodate", "Jones, Bo"), ("10.7100/nodate", "Smith, Ann")]  # existing person reused
    assert n_persons == 2
    assert run(pg_env, tmp_path, "--commit").returncode == 0 and state(filled_db) == (recs, links, n_persons)  # rerun: no change


def test_dc32_undo_reverses_the_commit(filled_db, pg_env, tmp_path):
    before = state(filled_db)
    r = run(pg_env, tmp_path, "--commit")
    backup = r.stdout.split("Undo file: ")[1].strip()
    assert run(pg_env, tmp_path, "--undo", backup).returncode == 0
    assert state(filled_db) == before
