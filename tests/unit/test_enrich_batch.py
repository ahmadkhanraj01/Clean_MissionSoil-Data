"""EB1 to EB9: batch lookups and miss cache of step 8 (Augmentation/Enrichment/enrich_missing_abstracts.py).
Pure logic, no database and no network."""
import datetime as dt
import importlib.util

import pytest

from tests.conftest import ROOT

pytestmark = pytest.mark.unit


@pytest.fixture(scope="module")
def en():
    spec = importlib.util.spec_from_file_location(
        "enrich_missing_abstracts", ROOT / "Augmentation/Enrichment/enrich_missing_abstracts.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def test_eb1_chunks_cover_every_doi_once(en):
    dois = [f"10.1/{i}" for i in range(205)]
    parts = list(en.chunks(dois, 100))
    assert [len(p) for p in parts] == [100, 100, 5]
    assert sum(parts, []) == dois


def test_eb2_only_plain_dois_go_into_list_filters(en):
    assert en.BATCHABLE.match("10.1023/a:1014269221934")          # colons are fine (checked on both APIs)
    assert en.BATCHABLE.match("10.1371/journal.pone.0000308")
    for odd in ("10.5194/bg-7-3301-2010,2010", "10.1/a|b", "10.1/a b", "doi:10.1/x", "https://doi.org/10.1/x"):
        assert not en.BATCHABLE.match(odd), odd


def test_eb3_crossref_list_reply_matches_case_insensitively(en):
    body = {"message": {"items": [{"DOI": "10.1/ABC", "abstract": "<jats:p>Text</jats:p>"},
                                  {"DOI": "10.1/known"}]}}
    states = en.batch_states(["10.1/abc", "10.1/Known", "10.1/missing"], en.parse_crossref_batch(body))
    assert states == {"10.1/abc": (en.FOUND, "Text"), "10.1/known": (en.KNOWN, None),
                      "10.1/missing": (en.ABSENT, None)}


def test_eb4_openalex_list_reply_strips_the_doi_prefix_and_rebuilds_text(en):
    body = {"results": [{"doi": "https://doi.org/10.1/X", "abstract_inverted_index": {"b": [1], "a": [0]}},
                        {"doi": "https://doi.org/10.1/y", "abstract_inverted_index": None}]}
    states = en.batch_states(["10.1/x", "10.1/y"], en.parse_openalex_batch(body))
    assert states == {"10.1/x": (en.FOUND, "a b"), "10.1/y": (en.KNOWN, None)}


def test_eb5_cache_expires_after_recheck_days(en):
    today = dt.date(2026, 12, 10)
    cache = {"10.1/old": {"result": "none", "checked": "2026-11-01"},
             "10.1/new": {"result": "none", "checked": "2026-12-01"},
             "10.1/bad": {"result": "none", "checked": "garbage"}}
    assert en.is_cached_miss(cache, "10.1/new", today, 30)
    assert not en.is_cached_miss(cache, "10.1/old", today, 30)
    assert not en.is_cached_miss(cache, "10.1/bad", today, 30)
    assert not en.is_cached_miss(cache, "10.1/unknown", today, 30)


def test_eb6_cache_round_trip(en, tmp_path):
    path = tmp_path / "c.json"
    en.save_cache(path, {"10.1/a": {"result": "none", "checked": "2026-12-10"}})
    assert en.load_cache(path) == {"10.1/a": {"result": "none", "checked": "2026-12-10"}}
    path.write_text("{broken")
    assert en.load_cache(path) == {}


def _fake(monkeypatch, en, crossref=None, datacite=None, openalex=None):
    """Replace the HTTP layer: dicts of doi -> (state, abstract); list calls built from the same tables."""
    crossref, datacite, openalex = crossref or {}, datacite or {}, openalex or {}
    calls = []

    def single(table, name):
        def f(doi):
            calls.append((name, doi))
            return table.get(doi, (en.ABSENT, None))
        return f

    def batch(table, name):
        def f(chunk):
            calls.append((name + "-list", tuple(chunk)))
            return {en.doi_key(d): table[d] for d in chunk if d in table} | \
                   {en.doi_key(d): (en.ABSENT, None) for d in chunk if d not in table}, "ok"
        return f

    monkeypatch.setattr(en, "lookup_crossref", single(crossref, "crossref"))
    monkeypatch.setattr(en, "lookup_datacite", single(datacite, "datacite"))
    monkeypatch.setattr(en, "lookup_openalex", single(openalex, "openalex"))
    monkeypatch.setattr(en, "crossref_batch", batch(crossref, "crossref"))
    monkeypatch.setattr(en, "openalex_batch", batch(openalex, "openalex"))
    monkeypatch.setattr(en, "datacite_batch", batch(datacite, "datacite"))
    return calls


@pytest.mark.parametrize("batch", [True, False], ids=["batch", "per-doi"])
def test_eb7_same_winner_as_the_per_doi_chain(en, monkeypatch, batch):
    calls = _fake(monkeypatch, en,
                  crossref={"10.1234/cr": (en.FOUND, "from crossref"), "10.1234/both": (en.FOUND, "crossref wins"),
                            "10.1234/cr-noabs": (en.KNOWN, None)},
                  datacite={"10.5281/dc": (en.FOUND, "from datacite")},
                  openalex={"10.1234/both": (en.FOUND, "openalex loses"), "10.1234/cr-noabs": (en.FOUND, "from openalex")})
    got = {}
    errors = en.lookup_all(["10.1234/cr", "10.1234/both", "10.1234/cr-noabs", "10.5281/dc", "10.1234/none"], 2, batch,
                           lambda k, a, reg: got.__setitem__(k, (a, reg)))
    assert got == {"10.1234/cr": ("from crossref", "crossref"), "10.1234/both": ("crossref wins", "crossref"),
                   "10.1234/cr-noabs": ("from openalex", "openalex"), "10.5281/dc": ("from datacite", "datacite")}
    assert errors == set()
    if batch:   # DataCite is asked only for DOIs Crossref does not hold
        asked = {d for n, c in calls if n == "datacite-list" for d in c}
        assert asked == {"10.5281/dc", "10.1234/none"}


def test_eb8_errors_are_reported_and_a_later_hit_still_counts(en, monkeypatch):
    _fake(monkeypatch, en, crossref={"10.1234/x": (en.ERROR, None), "10.1234/y": (en.ERROR, None)},
          openalex={"10.1234/y": (en.FOUND, "found later")})
    got = {}
    errors = en.lookup_all(["10.1234/x", "10.1234/y"], 2, False, lambda k, a, reg: got.__setitem__(k, a))
    assert got == {"10.1234/y": "found later"}
    assert errors == {"10.1234/x"}


def test_eb9_dois_missing_from_a_list_reply_get_a_single_lookup(en, monkeypatch):
    """Alias / merged DOIs: the list filter does not match them, the single-work lookup does."""
    _fake(monkeypatch, en)                               # list replies: nothing known
    monkeypatch.setattr(en, "lookup_crossref",
                        lambda d: (en.FOUND, "crossref alias") if d == "10.1234/cr-alias" else (en.ABSENT, None))
    monkeypatch.setattr(en, "lookup_openalex",
                        lambda d: (en.FOUND, "openalex merged") if d == "10.1234/oa-merged" else (en.ABSENT, None))
    got = {}
    errors = en.lookup_all(["10.1234/cr-alias", "10.1234/oa-merged", "10.1234/none"], 2, True,
                           lambda k, a, reg: got.__setitem__(k, (a, reg)))
    assert got == {"10.1234/cr-alias": ("crossref alias", "crossref"),
                   "10.1234/oa-merged": ("openalex merged", "openalex")}
    assert errors == set()
