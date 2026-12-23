"""EF10 to EF12: `harvest_eufarmbook_contributions.py --fix-dates` on the throwaway database, against a local
server standing in for the EU-FarmBook contribution API; then fill_validate_from_doi_completer.py carries the
repaired date into an already harmonized validate. Synthetic rows only.
"""
import json
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import psycopg2
import pytest

from tests.conftest import ROOT

pytestmark = pytest.mark.db

SCRIPT = ROOT / "Harvesting" / "EUFarmbook" / "harvest_eufarmbook_contributions.py"
FILL = ROOT / "Augmentation" / "Enrichment" / "fill_validate_from_doi_completer.py"
API = {"ddd4": 'ddd4 \\"creationDate\\":\\"$D2024-03-05T00:00:00.000Z\\"',      # not the stored "Jan 01"
       "aaa1": 'aaa1 ...\\"startDate\\":\\"$D2022-11-01T00:00:00.000Z\\",\\"creationDate\\":\\"$D2023-10-31T00:00:00.000Z\\"...'}
REC = "52000000-0000-0000-0000-000000000001"


class _Api(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        cid = self.path.rstrip("/").rsplit("/", 1)[1]
        self.server.asked.append(cid)
        body = API.get(cid, "<html>404</html>").encode()
        self.send_response(404)                  # the real API answers 404 with the full page
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture
def api():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Api)
    server.asked = []
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
def efb_db(pg):
    conn = psycopg2.connect(**pg)
    conn.autocommit = True
    cur = conn.cursor()
    cur.execute("TRUNCATE harvest.items, validate.records CASCADE")
    for ident, date in (("aaa1", "Oct 31"), ("bbb2", "May 23"), ("ccc3", "2020-01-02"), ("ddd4", "Jan 01")):
        obj = {"identifier": ident, "name": "Contribution " + ident, "dateCreated": date}
        cur.execute("""INSERT INTO harvest.items (identifier, identifiertype, resultobject, resulttype, hash, source, date)
                       VALUES (%s, 'eufarmbook_id', %s, 'schema.org', md5(%s), 'EUFARMBOOK', %s)""",
                    (ident, json.dumps(obj), ident, date))
    cur.execute("""INSERT INTO validate.records (id, identifier, title, abstract, resource_type, language, raw_metadata,
                   approval_status) VALUES (%s, 'aaa1', 'Cleaned title', '', 'Report', 'English', '{}', 'approved')""", (REC,))
    conn.close()
    yield pg
    conn = psycopg2.connect(**pg)
    conn.autocommit = True
    conn.cursor().execute("TRUNCATE harvest.items, validate.records CASCADE")
    conn.close()


def rows(pg):
    conn = psycopg2.connect(**pg)
    conn.autocommit = True
    cur = conn.cursor()
    cur.execute("SELECT identifier, date, resultobject::json->>'dateCreated' FROM harvest.items ORDER BY 1")
    out = cur.fetchall()
    conn.close()
    return out


def run(env, api, *args, script=SCRIPT):
    env = dict(env, EUFARMBOOK_PACE="0", EUFARMBOOK_BASE_URL=f"http://127.0.0.1:{api.server_port}", NO_PROXY="127.0.0.1,localhost")
    return subprocess.run([sys.executable, str(script), *args], capture_output=True, text=True, cwd=ROOT, env=env, timeout=120)


def test_ef10_dry_run_reads_and_asks_but_writes_nothing(efb_db, pg_env, api):
    before = rows(efb_db)
    r = run(dict(pg_env, MSP_READ_ONLY="1"), api, "--fix-dates")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "3 EUFARMBOOK items without a usable date" in r.stdout and "Dates found: 1; not found: 1" in r.stdout
    assert "month/day differ from the stored value: 1" in r.stdout
    assert rows(efb_db) == before and sorted(api.asked) == ["aaa1", "bbb2", "ddd4"]   # ccc3 already has a date


def test_ef11_commit_repairs_date_and_date_created_only(efb_db, pg_env, api):
    r = run(pg_env, api, "--fix-dates", "--commit")
    assert r.returncode == 0, r.stdout + r.stderr
    assert rows(efb_db) == [("aaa1", "2023-10-31", "2023-10-31"),
                            ("bbb2", "May 23", "May 23"),              # the API had nothing: left as it was
                            ("ccc3", "2020-01-02", "2020-01-02"),
                            ("ddd4", "Jan 01", "Jan 01")]             # a different day: left out


def test_ef12_the_fill_script_carries_the_repaired_date_into_validate(efb_db, pg_env, api, tmp_path):
    assert run(pg_env, api, "--fix-dates", "--commit").returncode == 0
    r = run(pg_env, api, "--commit", "--backup-dir", str(tmp_path), script=FILL)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "of which from EUFARMBOOK" in r.stdout
    conn = psycopg2.connect(**efb_db)
    conn.autocommit = True
    cur = conn.cursor()
    cur.execute("SELECT title, publication_date::date::text, resource_creation_date::date::text FROM validate.records")
    assert cur.fetchall() == [("Cleaned title", "2023-10-31", "2023-10-31")]
    conn.close()
