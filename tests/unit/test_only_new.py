"""NK1 to NK8: the --only-new filter of the Solr harvester. No database, no network."""
import importlib.util
import sys

import pytest

from tests.conftest import ROOT

pytestmark = pytest.mark.unit


@pytest.fixture(scope="module")
def hs():
    d = str(ROOT / "Harvesting/Solar_API")
    sys.path.insert(0, d)
    spec = importlib.util.spec_from_file_location("harvest_solr_records", ROOT / "Harvesting/Solar_API/harvest_solr_records.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def test_nk1_lowercases_plain_identifier(hs):
    assert hs.norm_key("OAI:Zenodo.org:123") == "oai:zenodo.org:123"


@pytest.mark.parametrize("s", ["https://doi.org/10.1234/ABC", "http://dx.doi.org/10.1234/abc", "doi:10.1234/abc"])
def test_nk2_doi_prefix_removed(hs, s):
    assert hs.norm_key(s) == "10.1234/abc"


@pytest.mark.parametrize("s", ["10.1234/abc.v2", "10.1234/abc/v3", "10.1234/abc-v10"])
def test_nk3_version_suffix_removed(hs, s):
    assert hs.norm_key(s) == "10.1234/abc"


def test_nk4_empty(hs):
    assert hs.norm_key("") == "" and hs.norm_key("  ") == "" and hs.norm_key(None) == ""


def test_nk5_all_hashes_known_means_all_skipped(hs):
    rows = [("a", "h1"), ("b", "h2"), ("c", "h3")]
    fresh, n_h, n_v = hs.filter_new(rows, {"h1", "h2", "h3"}, set())
    assert (fresh, n_h, n_v) == ([], 3, 0)


def test_nk6_doi_known_in_validate_with_other_case_is_skipped(hs):
    rows = [("https://DOI.org/10.1234/ABC.v2", "h1"), ("10.9999/new", "h2")]
    fresh, n_h, n_v = hs.filter_new(rows, set(), {hs.norm_key("10.1234/abc")})
    assert fresh == [("10.9999/new", "h2")] and (n_h, n_v) == (0, 1)


def test_nk7_empty_identifier_not_skipped_by_validate_check(hs):
    fresh, _, n_v = hs.filter_new([("", "h1")], set(), {""})
    assert fresh == [("", "h1")] and n_v == 0


def test_nk8_only_new_dry_run_never_writes(hs, monkeypatch):
    """--only-new --dry-run opens a connection but runs no INSERT and no commit."""
    executed, commits = [], []

    class Cur:
        def execute(self, sql, *a): executed.append(sql)
        def fetchall(self): return []
        def close(self): pass

    class Conn:
        autocommit = True
        def cursor(self): return Cur()
        def commit(self): commits.append(1)
        def rollback(self): pass
        def close(self): pass

    class Resp:
        status_code = 200
        text = ""
        def json(self): return {"response": {"numFound": 0, "docs": []}}

    class Sess:
        def post(self, *a, **k): return Resp()

    monkeypatch.setattr(hs.requests, "Session", Sess)
    monkeypatch.setattr(hs, "get_db_connection", lambda: Conn())
    monkeypatch.setattr(hs, "execute_values", lambda *a, **k: executed.append("INSERT"))
    hs.harvest_solr(dry_run=True, only_new=True)
    assert not any(s.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE")) for s in executed)
    assert commits == []
