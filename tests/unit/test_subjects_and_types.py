"""SB2 to SB7 (common.text_cleaning.clean_keyword_text) and RT1 to RT5 (resolve_types_from_doi_registries). No database."""
import importlib.util
import sys

import pytest

from tests.conftest import ROOT

pytestmark = pytest.mark.unit


@pytest.fixture(scope="module")
def ck():
    from common.text_cleaning import clean_keyword_text
    return clean_keyword_text


@pytest.fixture(scope="module")
def rt():
    spec = importlib.util.spec_from_file_location(
        "resolve_types", ROOT / "Augmentation/Resource_Types/resolve_types_from_doi_registries.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def test_sb2_whitespace_and_quotes_trimmed(ck):
    assert ck("  Soil ") == ["Soil"] and ck('"Soil moisture".') == ["Soil moisture"]


def test_sb3_html_removed_entities_unescaped(ck):
    assert ck("<i>zea mays</i>") == ["zea mays"] and ck("Soil &amp; Water") == ["Soil & Water"]


def test_sb4_semicolon_bundle_is_unbundled_and_deduplicated(ck):
    assert ck("Soil; Carbon; soil") == ["Soil", "Carbon"]


def test_sb5_classification_number_and_repository_prefix_stripped(ck):
    assert ck("0101 mathematics") == ["mathematics"] and ck("3103.12 foo bar") == ["foo bar"]
    assert ck("[shs.eco] economics") == ["economics"]


@pytest.mark.parametrize("raw", [None, "", "  ", "x", "7", "2300", "37.4.3", "2020-01-31", "https://example.org/x"])
def test_sb6_noise_is_dropped(ck, raw):
    assert ck(raw) == []


@pytest.mark.parametrize("raw", ["Soil", "Carbon (soil)", "Soil & Water", "zea mays", "Soil; Carbon"])
def test_sb7_idempotent(ck, raw):
    once = ck(raw)
    assert [x for o in once for x in ck(o)] == once


def test_sb_square_bracket_label_is_unwrapped(ck):
    assert ck("[Soil]") == ["Soil"]


@pytest.mark.parametrize("ident,want", [
    ("https://doi.org/10.1234/ABC.", "10.1234/abc"),
    ("doi:10.5281/zenodo.123", "10.5281/zenodo.123"),
    ("10.1000/x%2Fy", "10.1000/x/y"),
    ("oai:zenodo.org:123", None),
    ("https://youtu.be/10.1234/abc", None),
    ("practice-abstract--25", None),
])
def test_rt_extract_doi(rt, ident, want):
    assert rt.extract_doi(ident) == want


class Resp:
    def __init__(self, status, body=None):
        self.status_code, self._b = status, body or {}
    def json(self): return self._b


class Sess:
    def __init__(self, crossref, datacite):
        self.crossref, self.datacite, self.calls = crossref, datacite, []
    def get(self, url, **k):
        self.calls.append(url)
        return self.crossref if "crossref" in url else self.datacite


def test_rt1_crossref_type_maps_to_class(rt):
    s = Sess(Resp(200, {"message": {"type": "journal-article"}}), Resp(404))
    assert rt.lookup("10.1/x", s, "") == ("journal-article", "article", "crossref") and len(s.calls) == 1


def test_rt1_falls_back_to_datacite_on_404(rt):
    s = Sess(Resp(404), Resp(200, {"data": {"attributes": {"types": {"resourceTypeGeneral": "Dataset"}}}}))
    assert rt.lookup("10.5281/z", s, "") == ("Dataset", "dataset", "datacite")


def test_rt5_not_found_anywhere(rt):
    assert rt.lookup("10.1/x", Sess(Resp(404), Resp(404)), "") == (None, None, "none")


def _row(rt, **k):
    import pandas as pd
    return rt.decide(pd.Series({"doi": "10.1/x", "registry_class": "article", "msp_type": "Journal Article",
                                "ogc_type": "Dataset", **k}))


def test_rt2_both_sides_match_gives_msp(rt):
    assert _row(rt, ogc_type="Journal Article")["correct_side"] == "msp"


def test_rt3_only_ogc_matches(rt):
    r = _row(rt, msp_type="Dataset", ogc_type="Journal Article")
    assert r["correct_side"] == "ogc" and r["correct_type"] == "Journal Article"


def test_rt3b_only_msp_matches(rt):
    assert _row(rt)["correct_side"] == "msp"


def test_rt4_registry_answers_but_neither_matches(rt):
    assert _row(rt, msp_type="Report", ogc_type="Dataset")["correct_side"] == "neither"


@pytest.mark.parametrize("kw", [{"doi": None}, {"registry_class": None}, {"registry_class": float("nan")}])
def test_rt5_no_doi_or_no_answer_is_unresolved(rt, kw):
    assert _row(rt, **kw)["correct_side"] == "unresolved"


def test_rt6_cached_doi_is_not_looked_up_again(rt, monkeypatch, tmp_path):
    import json
    (tmp_path / "in.csv").write_text("identifier,msp_type,ogc_type\nhttps://doi.org/10.1234/a,Journal Article,Dataset\n"
                                     "https://doi.org/10.1234/b,Journal Article,Dataset\n")
    (tmp_path / "cache.json").write_text(json.dumps({"10.1234/a": ["journal-article", "article", "crossref"]}))
    calls = []
    monkeypatch.setattr(rt, "lookup", lambda d, s, e: calls.append(d) or ("dataset", "dataset", "datacite"))
    monkeypatch.setattr(rt.time, "sleep", lambda *_: None)
    monkeypatch.setattr(sys, "argv", ["x", "--infile", str(tmp_path / "in.csv"), "--outfile", str(tmp_path / "out.csv"),
                                      "--cache", str(tmp_path / "cache.json"), "--workers", "1"])
    rt.main()
    assert calls == ["10.1234/b"]                                          # only the uncached DOI
    assert set(json.loads((tmp_path / "cache.json").read_text())) == {"10.1234/a", "10.1234/b"}
    assert "correct_side" in (tmp_path / "out.csv").read_text()
