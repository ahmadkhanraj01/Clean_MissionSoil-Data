"""DC20 to DC27: step 9 (Augmentation/Enrichment/complete_doi_metadata.py) on the throwaway database.

A local HTTP server stands in for Crossref, DataCite and the OpenAIRE Graph, with the list-request
shapes the script sends. Synthetic DOIs and rows only. DC25 runs the real harmonizer (step 11)
afterwards and checks that the date and the authors reach validate, and the publisher does not.
"""
import json
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import psycopg2
import pytest

from tests.conftest import ROOT

pytestmark = pytest.mark.db

SCRIPT = ROOT / "Augmentation" / "Enrichment" / "complete_doi_metadata.py"
HARMONIZE = ROOT / "Harmonize" / "harmonize_all_to_validate.py"

# (identifier, source, resultobject): what each item already has decides what is asked
ITEMS = [
    ("10.7001/cr.article", "dctest", {"name": "Crossref article", "description": "x"}),
    ("10.7001/dc.dataset", "dctest", {"name": "DataCite dataset", "description": "x", "publisher": "Kept Publisher"}),
    ("10.7001/pub.only", "dctest", {"name": "Only the publisher missing", "datePublished": "2002", "author": [{"name": "Y, Y"}]}),
    ("10.7001/oa.only", "dctest", {"name": "OpenAIRE only", "description": "x"}),
    ("10.7001/nowhere", "dctest", {"name": "Not registered", "description": "x"}),
    ("10.7001/complete", "dctest", {"name": "Complete", "datePublished": "2001", "author": [{"name": "Z, Z"}],
                                    "publisher": "P"}),
    ("10.7001/project", "dctest", {"name": "A project", "additionalType": "project"}),
    ("oai:repo:9", "dctest", {"name": "DOI in link", "url": "https://doi.org/10.7001/CR.LINKED"}),
]
CROSSREF = {
    "10.7001/cr.article": {"issued": {"date-parts": [[2019, 4, 2]]}, "publisher": "Crossref Pub",
                           "author": [{"family": "Smith", "given": "Ann"}, {"family": "Jones", "given": "Bo"}]},
    "10.7001/cr.linked": {"issued": {"date-parts": [[2018]]}, "publisher": "Linked Pub"},
    "10.7001/dc.dataset": {"publisher": "Crossref-listed Pub"},      # Crossref has it without a date or authors
    "10.7001/project": {"issued": {"date-parts": [[2024, 1, 1]]}, "publisher": "Publications Office"},
}
DATACITE = {
    "10.7001/dc.dataset": {"publicationYear": 2021, "publisher": "Zenodo",
                           "dates": [{"date": "2021-03-04", "dateType": "Issued"}],
                           "creators": [{"name": "Doe, Jane", "nameType": "Personal", "familyName": "Doe", "givenName": "Jane"}]},
}
OA_ID = "od______2101::" + "f" * 32
OPENAIRE_BY_ID = {OA_ID: {"id": OA_ID, "publicationDate": "2026-04-15",
                          "authors": [{"fullName": "Ferrari, Elena", "name": "Elena", "surname": "Ferrari"}]}}
DATAEUROPA = {"ds-1~~1": {"issued": "2018-11-20T00:00:00", "publisher": {"name": "DOV"}},
              "ds-3": {"issued": "2010-01-01"}}
OPENAIRE = [{"pids": [{"scheme": "doi", "value": "10.7001/oa.only"}], "publicationDate": "2020-06-30",
             "publisher": "OpenAIRE Pub", "authors": [{"fullName": "Roe, Rick", "name": "Rick", "surname": "Roe"}]}]


class _Registry(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        u = urlsplit(self.path)
        q = parse_qs(u.query)
        srv = self.server
        if srv.pg:                              # is the script holding a DB transaction open meanwhile?
            c = psycopg2.connect(**srv.pg)
            c.autocommit = True
            cur = c.cursor()
            cur.execute("""SELECT count(*) FROM pg_stat_activity WHERE state = 'idle in transaction'
                           AND query LIKE 'SELECT hash, identifier, source, resultobject, date FROM harvest.items%'""")
            srv.idle_in_tx = max(srv.idle_in_tx, cur.fetchone()[0])
            c.close()
        if srv.fail:
            return self._send(503, {})
        if u.path.startswith("/dataeuropa/"):
            ds = u.path.split("/", 2)[2]
            srv.asked.append(("dataeuropa", [ds]))
            return self._send(200, {"result": DATAEUROPA[ds]}) if ds in DATAEUROPA else self._send(404, {})
        if u.path == "/openaire" and "id" in q:
            srv.asked.append(("openaire_id", q["id"]))
            assert len(q["id"]) <= 10
            return self._send(200, {"results": [OPENAIRE_BY_ID[i] for i in q["id"] if i in OPENAIRE_BY_ID]})
        if u.path == "/crossref":
            dois = [p[4:] for p in q["filter"][0].split(",")]
            srv.asked.append(("crossref", dois))
            body = {"message": {"items": [dict(CROSSREF[d], DOI=d.upper()) for d in dois if d in CROSSREF]}}
        elif u.path == "/datacite":
            dois = [p.split('"')[1] for p in q["query"][0].split(" OR ")]
            srv.asked.append(("datacite", dois))
            body = {"data": [{"id": d, "attributes": DATACITE[d]} for d in dois if d in DATACITE]}
        else:
            dois = q["pid"]
            srv.asked.append(("openaire", dois))
            assert len(dois) <= 10
            body = {"results": [r for r in OPENAIRE if r["pids"][0]["value"] in dois]}
        self._send(200, body)

    def _send(self, code, body):
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


@pytest.fixture
def registry():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Registry)
    server.asked, server.fail, server.pg, server.idle_in_tx = [], False, None, 0
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
def items_db(pg):
    conn = psycopg2.connect(**pg)
    conn.autocommit = True
    cur = conn.cursor()
    cur.execute("TRUNCATE harvest.items, validate.records CASCADE")
    for ident, src, obj in ITEMS:
        cur.execute("""INSERT INTO harvest.items (identifier, identifiertype, uri, resultobject, resulttype, hash, source, title)
                       VALUES (%s, %s, %s, %s, 'schema.org', md5(%s), %s, %s)""",
                    (ident, "doi" if ident.startswith("10.") else "uri", "https://doi.org/" + ident,
                     json.dumps(obj), ident + ":" + src, src, obj["name"]))
    cur.execute("""INSERT INTO harvest.items (identifier, identifiertype, resultobject, resulttype, hash, source)
                   VALUES ('10.7001/yaml', 'doi', 'mcf: x', 'yaml', md5('yaml'), 'dctest')""")   # not schema.org: left alone
    conn.close()
    yield pg
    conn = psycopg2.connect(**pg)
    conn.autocommit = True
    conn.cursor().execute("TRUNCATE harvest.items, validate.records CASCADE")
    conn.close()


def items(pg):
    conn = psycopg2.connect(**pg)
    conn.autocommit = True                     # a failed assert must not leave a transaction open (teardown TRUNCATE)
    cur = conn.cursor()
    cur.execute("SELECT identifier, resultobject, doimetadata FROM harvest.items WHERE resulttype = 'schema.org'")
    out = {i: (json.loads(r), json.loads(m) if m else None) for i, r, m in cur.fetchall()}
    conn.close()
    return out


def run(env, tmp_path, registry, *args, script=SCRIPT):
    base = f"http://127.0.0.1:{registry.server_port}"
    env = dict(env, CROSSREF_WORKS_API=base + "/crossref", DATACITE_WORKS_API=base + "/datacite",
               OPENAIRE_API=base + "/openaire", DATAEUROPA_DATASETS_API=base + "/dataeuropa", DOI_COMPLETER_PACE="0", DOI_COMPLETER_BACKOFF="0",
               NO_PROXY="127.0.0.1,localhost")
    extra = ["--cache", str(tmp_path / "cache.json")] if script == SCRIPT else []
    return subprocess.run([sys.executable, str(script), *extra, *args],
                          capture_output=True, text=True, cwd=ROOT, env=env, timeout=300)


def test_dc20_dry_run_reads_the_db_only_and_saves_the_cache(items_db, pg_env, tmp_path, registry):
    before = items(items_db)
    r = run(dict(pg_env, MSP_READ_ONLY="1"), tmp_path, registry)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "DRY RUN" in r.stdout and items(items_db) == before
    assert "Items to complete: 5 " in r.stdout          # complete, publisher-only, project and yaml are not asked
    assert "projects (skipped) 1" in r.stdout
    cache = json.loads((tmp_path / "cache.json").read_text())
    assert set(cache) == {"10.7001/cr.article", "10.7001/dc.dataset", "10.7001/oa.only", "10.7001/nowhere",
                          "10.7001/cr.linked"}
    assert cache["10.7001/cr.article"]["fields"]["publisher"] == "Crossref Pub"   # kept, for doimetadata
    assert cache["10.7001/nowhere"]["fields"] == {}                    # answered with nothing: cached too
    asked = {d for _, ds in registry.asked for d in ds}
    assert not asked & {"10.7001/project", "10.7001/complete", "10.7001/pub.only"}


def test_dc21_commit_fills_missing_fields_first_source_wins(items_db, pg_env, tmp_path, registry):
    r = run(pg_env, tmp_path, registry, "--commit")
    assert r.returncode == 0, r.stdout + r.stderr
    got = items(items_db)
    art, meta = got["10.7001/cr.article"]
    assert art["datePublished"] == "2019-04-02" and "publisher" not in art      # publisher only in doimetadata
    assert art["author"] == [{"@type": "Person", "name": "Smith, Ann"}, {"@type": "Person", "name": "Jones, Bo"}]
    assert meta["doi"] == "10.7001/cr.article" and meta["publisher"] == "Crossref Pub" and meta["sources"] == {
        "datePublished": "crossref", "author": "crossref", "publisher": "crossref"}
    ds, meta = got["10.7001/dc.dataset"]
    assert ds["publisher"] == "Kept Publisher"                          # never overwritten
    assert ds["datePublished"] == "2021-03-04" and ds["author"] == [{"@type": "Person", "name": "Doe, Jane"}]
    assert meta["publisher"] == "Crossref-listed Pub" and meta["sources"] == {        # first source wins, per field
        "datePublished": "datacite", "author": "datacite", "publisher": "crossref"}
    oa, meta = got["10.7001/oa.only"]
    assert oa["datePublished"] == "2020-06-30" and meta["sources"]["author"] == "openaire"
    linked, meta = got["oai:repo:9"]
    assert linked["datePublished"] == "2018" and meta["doi_from"] == "link"
    original = {ident: obj for ident, _, obj in ITEMS}
    for untouched in ("10.7001/nowhere", "10.7001/complete", "10.7001/project", "10.7001/pub.only"):
        assert got[untouched] == (original[untouched], None)
    assert "Items completed: 4 " in r.stdout


def test_dc22_each_source_is_asked_only_for_what_is_still_missing(items_db, pg_env, tmp_path, registry):
    run(pg_env, tmp_path, registry)
    by_source = {}
    for src, ds in registry.asked:
        by_source.setdefault(src, set()).update(ds)
    assert "10.7001/cr.article" in by_source["crossref"]
    assert "10.7001/cr.article" not in by_source.get("datacite", set())   # Crossref gave date and authors
    assert "10.7001/dc.dataset" in by_source["datacite"]
    assert by_source["openaire"] <= {"10.7001/oa.only", "10.7001/nowhere", "10.7001/cr.linked", "10.7001/dc.dataset"}


def test_dc23_cached_answers_are_reused_without_requests(items_db, pg_env, tmp_path, registry):
    run(pg_env, tmp_path, registry)                                    # dry run fills the cache
    registry.asked.clear()
    r = run(pg_env, tmp_path, registry, "--commit")
    assert r.returncode == 0 and registry.asked == []
    assert "to ask: 0" in r.stdout and "Items completed: 4 " in r.stdout


def test_dc24_failed_requests_are_not_cached(items_db, pg_env, tmp_path, registry):
    registry.fail = True
    before = items(items_db)
    r = run(pg_env, tmp_path, registry, "--commit")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "had a failed request" in r.stdout and items(items_db) == before
    assert not (tmp_path / "cache.json").exists() or json.loads((tmp_path / "cache.json").read_text()) == {}


def test_dc25_harmonizer_turns_the_completed_fields_into_validate_rows(items_db, pg_env, tmp_path, registry):
    assert run(pg_env, tmp_path, registry, "--commit").returncode == 0
    r = run(pg_env, tmp_path, registry, "--source", "dctest", script=HARMONIZE)
    assert r.returncode == 0, (r.stdout + r.stderr)[-2000:]
    conn = psycopg2.connect(**items_db)
    conn.autocommit = True
    cur = conn.cursor()
    cur.execute("""SELECT r.publication_date::date::text, array_agg(DISTINCT p.name ORDER BY p.name)
                   FROM validate.records r JOIN validate.record_person rp ON rp.record_id = r.id
                   JOIN validate.persons p ON p.id = rp.person_id WHERE r.identifier = '10.7001/cr.article'
                   GROUP BY 1""")
    assert cur.fetchone() == ("2019-04-02", ["Jones, Bo", "Smith, Ann"])
    cur.execute("""SELECT o.name FROM validate.records r JOIN validate.record_organization ro ON ro.record_id = r.id
                   JOIN validate.organizations o ON o.id = ro.organization_id WHERE r.identifier = '10.7001/cr.article'""")
    orgs = [x for (x,) in cur.fetchall()]
    conn.close()
    assert orgs == []                                  # the registry publisher does not become an organisation


def test_dc26_no_db_transaction_is_held_during_the_lookups(items_db, pg_env, tmp_path, registry):
    """The lookups take ~25 min on dev; a connection idle in transaction that long was dropped by the
    network and the run hung on its final ROLLBACK (2026-12-18). The script now closes it first."""
    registry.pg = items_db
    r = run(pg_env, tmp_path, registry, "--commit")
    assert r.returncode == 0, r.stdout + r.stderr
    assert registry.asked and registry.idle_in_tx == 0
    assert "Items completed: 4 " in r.stdout                           # the write still happens, on a new connection


def test_dc27_openaire_ids_and_data_europa_datasets_without_a_doi(items_db, pg_env, tmp_path, registry):
    rows = [("50|" + OA_ID, {"name": "Urban Soil Conversations"}),
            ("http://data.europa.eu/88u/dataset/ds-1~~1", {"name": "Boreholes"}),
            ("http://data.europa.eu/88u/dataset/ds-2", {"name": "Withdrawn"}),                       # 404
            ("http://data.europa.eu/88u/dataset/ds-3", {"name": "Dated", "datePublished": "2009"}),   # only authors missing
            ("eufarmbook-hex-id", {"name": "No key"})]
    conn = psycopg2.connect(**items_db)
    conn.autocommit = True
    for ident, obj in rows:
        conn.cursor().execute("""INSERT INTO harvest.items (identifier, identifiertype, resultobject, resulttype, hash, source)
                                 VALUES (%s, 'uri', %s, 'schema.org', md5(%s), 'idtest')""", (ident, json.dumps(obj), ident))
    conn.close()
    r = run(pg_env, tmp_path, registry, "--commit", "--source", "idtest")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "Items to complete: 3 " in r.stdout and "by openaire 1, dataeuropa 2" in r.stdout
    asked = {(s, d) for s, ds in registry.asked for d in ds}
    assert asked == {("openaire_id", OA_ID), ("dataeuropa", "ds-1~~1"), ("dataeuropa", "ds-2")}   # ds-3 not asked
    got = items(items_db)
    oa, meta = got["50|" + OA_ID]
    assert oa["datePublished"] == "2026-04-15" and oa["author"] == [{"@type": "Person", "name": "Ferrari, Elena"}]
    assert meta["id"] == OA_ID and meta["id_scheme"] == "openaire" and "doi" not in meta
    ds, meta = got["http://data.europa.eu/88u/dataset/ds-1~~1"]
    assert ds["datePublished"] == "2018-11-20" and "author" not in ds and "publisher" not in ds
    assert meta == {"id": "ds-1~~1", "id_scheme": "data.europa.eu", "id_from": "identifier", "completed": meta["completed"],
                    "sources": {"datePublished": "dataeuropa", "publisher": "dataeuropa"}, "publisher": "DOV"}
    for untouched in ("http://data.europa.eu/88u/dataset/ds-2", "http://data.europa.eu/88u/dataset/ds-3", "eufarmbook-hex-id"):
        assert got[untouched][1] is None
    cache = json.loads((tmp_path / "cache.json").read_text())
    assert cache["dataeuropa:ds-2"]["fields"] == {}                    # withdrawn: answered, not asked again
    registry.asked.clear()
    assert run(pg_env, tmp_path, registry, "--source", "idtest").returncode == 0 and registry.asked == []
