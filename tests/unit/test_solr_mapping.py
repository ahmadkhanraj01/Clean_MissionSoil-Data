"""SM1 to SM3: Solr doc -> harvest.items row (map_doc_to_row). No database, no network."""
import hashlib
import importlib.util
import json
import sys

import pytest

from tests.conftest import ROOT

pytestmark = pytest.mark.unit


@pytest.fixture(scope="module")
def hs():
    d = str(ROOT / "Harvesting/Solar_API")
    sys.path.insert(0, d)
    spec = importlib.util.spec_from_file_location(
        "harvest_solr_records", ROOT / "Harvesting/Solar_API/harvest_solr_records.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def test_sm1_maps_identifier_source_project_and_schema(hs):
    doc = {"identifier": "10.1234/abc", "title": "A soil title", "abstract": "An abstract",
           "type": "Dataset", "sources": ["openaire"], "date_publication": "2020-01-01",
           "project": "Soil Project"}
    row = hs.map_doc_to_row(doc)
    assert row[0] == "10.1234/abc"
    assert row[4] == "schema.org"
    assert row[5] == "Dataset"
    assert row[6] == "A soil title"
    assert row[7] == "openaire"
    assert row[10] == "Soil Project"
    assert row[11] == hashlib.md5(b"10.1234/abc:openaire").hexdigest()
    assert json.loads(row[3])["name"] == "A soil title"


def test_sm2_no_identifier_hashes_the_whole_doc(hs):
    doc = {"title": "No identifier here", "type": "Dataset"}
    row = hs.map_doc_to_row(doc)
    assert row[0] == ""
    assert row[11] == hashlib.md5(json.dumps(doc, sort_keys=True).encode("utf-8")).hexdigest()
    assert row[6] == "No identifier here"


def test_sm3_unknown_fields_still_produce_a_row(hs):
    row = hs.map_doc_to_row({"identifier": "10.1234/min", "title": "T", "type": "Other"})
    assert len(row) == 12 and row[0] == "10.1234/min" and row[9] is None


class _Cur:
    def __init__(self, fail=False):
        self.fail, self.closed = fail, False

    def execute(self, sql):
        if self.fail:
            raise RuntimeError("no records table")

    def fetchall(self):
        return [("10.1234/ABC",), (None,), ("",)]

    def close(self):
        self.closed = True


class _Conn:
    def __init__(self, fail=False):
        self.cur, self.rolled = _Cur(fail), False

    def cursor(self):
        return self.cur

    def rollback(self):
        self.rolled = True


def test_sm4_load_known_keys_normalises_and_skips_empty(hs):
    conn = _Conn()
    assert hs.load_known_keys(conn) == {"10.1234/abc"}
    assert conn.cur.closed


def test_sm5_load_known_keys_missing_table_rolls_back(hs):
    conn = _Conn(fail=True)
    assert hs.load_known_keys(conn) == set()
    assert conn.rolled and conn.cur.closed
