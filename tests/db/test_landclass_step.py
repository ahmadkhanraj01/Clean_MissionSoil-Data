"""LC20 to LC24: step 45 (Augmentation/LandClass/classify_land.py) on the throwaway database.

A local HTTP server stands in for the Mistral API: it scores 0.9 for a class whose code is written
as [CODE] in the record text, and the land use gate answers 0.9 for [GATE]. Synthetic rows only.
"""
import json
import re
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import psycopg2
import pytest

from tests.conftest import ROOT

pytestmark = pytest.mark.db

SCRIPT = ROOT / "Augmentation" / "LandClass" / "classify_land.py"
R = {k: f"40000000-0000-0000-0000-00000000000{i}" for i, k in enumerate(
    ["carry", "exists", "maize", "none", "notext", "forestry"], start=1)}
OLD_CARRY = "49000000-0000-0000-0000-000000000001"

RECORDS = [   # (key, identifier, title)
    ("carry", "https://doi.org/10.1/Carry", "Woodland plots, no land use named"),
    ("exists", "lc-exists", "Lake survey [G]"),
    ("maize", "lc-maize", "Maize fields [B] [B10] [B16] [GATE] [U1] [U11] [U111]"),
    ("none", "lc-none", "Soil enzyme kinetics in the laboratory"),
    ("notext", "lc-notext", ""),
    ("forestry", "lc-forestry", "Timber harvest [GATE] [U1] [U12]"),
]


class _Mistral(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        user = body["messages"][1]["content"]
        texts = re.split(r"(?m)^Record \d+:\n", user)[1:]
        props = body["response_format"]["json_schema"]["schema"]["properties"]
        out = {f"r{i + 1}": {c: (0.9 if f"[{c}]" in t else 0.0) for c in props[f"r{i + 1}"]["required"]}
               for i, t in enumerate(texts)}
        self.server.seen.append((list(props["r1"]["required"]), [t.split("\n")[0] for t in texts]))
        data = json.dumps({"choices": [{"message": {"content": json.dumps(out)}}],
                           "usage": {"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110}}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


@pytest.fixture
def mistral():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Mistral)
    server.seen = []
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
def land_db(pg):
    conn = psycopg2.connect(**pg)
    conn.autocommit = True
    cur = conn.cursor()
    cur.execute("TRUNCATE validate.records, validate.landcover_types, validate.landuse_types CASCADE")
    for key, ident, title in RECORDS:
        cur.execute("""INSERT INTO validate.records (id, identifier, title, abstract, resource_type, language,
                       publication_date, raw_metadata, approval_status)
                       VALUES (%s, %s, %s, '', 'Publication', 'English', '2020-01-01', '{}', 'approved')""",
                    (R[key], ident, title))
    cur.execute("""INSERT INTO validate.record_landcover (record_id, codes, probabilities, l1_codes, n_labels, run_id)
                   VALUES (%s, '{G}', '{G=0.80}', '{G}', 1, 'manual')""", (R["exists"],))
    # the labels of an earlier load: `metadata` still has them under an old id and a DOI-URL identifier
    cur.execute("""DROP SCHEMA IF EXISTS metadata CASCADE; CREATE SCHEMA metadata;
        CREATE TABLE metadata.records (id uuid PRIMARY KEY, identifier text);
        CREATE TABLE metadata.record_landcover (LIKE validate.record_landcover INCLUDING DEFAULTS);""")
    cur.execute("INSERT INTO metadata.records VALUES (%s, '10.1/carry')", (OLD_CARRY,))
    cur.execute("""INSERT INTO metadata.record_landcover (record_id, codes, probabilities, l1_codes, l2_codes, n_labels, run_id)
                   VALUES (%s, '{C10}', '{C10=0.90}', '{C}', '{C10}', 1, '20261014-144936')""", (OLD_CARRY,))
    conn.close()
    yield pg
    conn = psycopg2.connect(**pg)
    conn.autocommit = True
    conn.cursor().execute("DROP SCHEMA IF EXISTS metadata CASCADE; "
                          "TRUNCATE validate.records, validate.landcover_types, validate.landuse_types CASCADE")
    conn.close()


def state(pg):
    conn = psycopg2.connect(**pg)
    cur = conn.cursor()
    names = {v: k for k, v in R.items()}
    out = {}
    for t in ("record_landcover", "record_landuse"):
        cur.execute(f"SELECT record_id::text, codes, l1_codes, l2_codes, l3_codes, run_id FROM validate.{t}")
        out[t] = {names[r[0]]: r[1:] for r in cur.fetchall()}
    for t in ("landcover_types", "landuse_types"):
        cur.execute(f"SELECT count(*), count(parent_code) FROM validate.{t}")
        out[t] = cur.fetchone()
    conn.close()
    return out


def run(env, tmp_path, mistral, *args, key="test-key"):
    env = dict(env, MISTRAL_API_KEY=key, MISTRAL_URL=f"http://127.0.0.1:{mistral.server_port}/v1/chat/completions",
               MISTRAL_CONCURRENCY="2", NO_PROXY="127.0.0.1,localhost")
    return subprocess.run([sys.executable, str(SCRIPT), "--cache-dir", str(tmp_path / "cache"), *args],
                          capture_output=True, text=True, cwd=ROOT, env=env, timeout=120)


def test_lc20_dry_run_writes_nothing_and_calls_no_api(land_db, pg_env, tmp_path, mistral):
    before = state(land_db)
    r = run(pg_env, tmp_path, mistral)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "DRY RUN" in r.stdout and mistral.seen == [] and not (tmp_path / "cache").exists()
    assert re.search(r"\[landcover\].*?carry-over\s+1 .*?to classify\s+3\b", r.stdout, re.S)
    assert state(land_db) == before


def test_lc21_commit_carries_over_then_classifies_the_rest(land_db, pg_env, tmp_path, mistral):
    r = run(pg_env, tmp_path, mistral, "--commit")
    assert r.returncode == 0, r.stdout + r.stderr
    s = state(land_db)
    assert s["landcover_types"] == (99, 91) and s["landuse_types"] == (52, 48)   # every class, parents filled
    lc, lu = s["record_landcover"], s["record_landuse"]
    assert lc["carry"] == (["C10"], ["C"], ["C10"], [], "20261014-144936")         # by DOI-normalised identifier
    assert lc["exists"] == (["G"], ["G"], [], [], "manual")                         # an existing row is not touched
    assert lc["maize"][:4] == (["B16"], ["B"], ["B10"], ["B16"])
    assert lu["maize"][0] == ["U111"] and lu["forestry"][:4] == (["U120"], ["U1"], ["U12"], ["U120"])
    assert set(lc) == {"carry", "exists", "maize"} and set(lu) == {"maize", "forestry"}
    # who was sent: never the carried/existing land cover rows or the record without text
    title = {k: "Title: " + t for k, _, t in RECORDS}
    land_cover_l1 = {t for codes, titles in mistral.seen if "A" in codes for t in titles}
    assert land_cover_l1 == {title["maize"], title["none"], title["forestry"]}
    gated = {t for codes, titles in mistral.seen if codes == ["GATE"] for t in titles}   # land use: no record has a row yet
    assert gated == {title[k] for k in ("carry", "exists", "maize", "none", "forestry")}
    assert "COMMITTED" in r.stdout


def test_lc22_second_run_uses_the_cache_and_changes_nothing(land_db, pg_env, tmp_path, mistral):
    assert run(pg_env, tmp_path, mistral, "--commit").returncode == 0
    first, calls = state(land_db), len(mistral.seen)
    r = run(pg_env, tmp_path, mistral, "--commit")
    assert r.returncode == 0, r.stdout + r.stderr
    assert len(mistral.seen) == calls and state(land_db) == first
    assert "Mistral: 0 records to send" in r.stdout


def test_lc23_cache_survives_a_rebuild_with_new_record_ids(land_db, pg_env, tmp_path, mistral):
    assert run(pg_env, tmp_path, mistral, "--commit").returncode == 0
    calls = len(mistral.seen)
    conn = psycopg2.connect(**land_db)
    conn.autocommit = True
    cur = conn.cursor()                                   # a rebuild: same identifier, new id, no label rows yet
    cur.execute("DELETE FROM validate.records WHERE id = %s", (R["maize"],))
    cur.execute("""INSERT INTO validate.records (id, identifier, title, abstract, resource_type, language,
                   publication_date, raw_metadata, approval_status) VALUES ('40000000-0000-0000-0000-0000000000ff',
                   'LC-MAIZE', 'Maize fields [B] [B10] [B16] [GATE] [U1] [U11] [U111]', '', 'Publication',
                   'English', '2020-01-01', '{}', 'approved')""")
    conn.close()
    r = run(pg_env, tmp_path, mistral, "--commit")
    assert r.returncode == 0, r.stdout + r.stderr
    assert len(mistral.seen) == calls                     # labels came from the cache, no API call
    conn = psycopg2.connect(**land_db)
    cur = conn.cursor()
    cur.execute("SELECT codes FROM validate.record_landcover WHERE record_id = '40000000-0000-0000-0000-0000000000ff'")
    assert cur.fetchone() == (["B16"],)
    conn.close()


def test_lc24_without_a_key_it_commits_the_carry_over_and_exits_1(land_db, pg_env, tmp_path, mistral):
    r = run(pg_env, tmp_path, mistral, "--commit", key="")
    assert r.returncode == 1, r.stdout + r.stderr
    assert "MISTRAL_API_KEY" in r.stdout and mistral.seen == []
    s = state(land_db)
    assert set(s["record_landcover"]) == {"carry", "exists"} and s["landcover_types"][0] == 99
    r = run(pg_env, tmp_path, mistral, "--commit", "--no-classify", key="")
    assert r.returncode == 0 and "--no-classify" in r.stdout


def test_lc25_carry_over_from_another_database_is_read_only(land_db, pg_env, tmp_path, mistral):
    """--source-db N reads the labels through DB_*N (here the same throwaway database) in a read-only session."""
    env = dict(pg_env, **{f"DB_{k}9": pg_env[f"DB_{k}"] for k in ("HOST", "PORT", "NAME", "USER", "PASSWORD")})
    r = run(env, tmp_path, mistral, "--commit", "--no-classify", "--source-db", "9", "--source", "metadata")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "carry-over from 'msp_test.metadata'" in r.stdout and mistral.seen == []
    assert state(land_db)["record_landcover"]["carry"][0] == ["C10"]
    bad = dict(pg_env, DB_HOST9="")
    r = run(bad, tmp_path, mistral, "--source-db", "9")
    assert r.returncode != 0 and "DB_HOST9" in (r.stdout + r.stderr)
