"""DC1 to DC18: step 9 (Augmentation/Enrichment/complete_doi_metadata.py) logic. No database, no network.

The reply shapes are cut down from real Crossref, DataCite and OpenAIRE Graph replies (2026-12-18).
"""
import datetime as dt
import importlib.util

import pytest

from tests.conftest import ROOT

_spec = importlib.util.spec_from_file_location("complete_doi_metadata",
                                               ROOT / "Augmentation" / "Enrichment" / "complete_doi_metadata.py")
dc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(dc)


@pytest.mark.parametrize("ident, key", [
    ("10.1038/Nature12373", "10.1038/nature12373"),
    ("https://doi.org/10.1038/nature12373.", "10.1038/nature12373"),
    ("http://dx.doi.org/10.5281/zenodo.1", "10.5281/zenodo.1"),
])
def test_dc1_doi_key_strips_url_and_case(ident, key):
    assert dc.doi_key(ident) == key


def test_dc2_doi_from_identifier_or_exactly_one_link():
    assert dc.item_doi("10.1234/A", {}) == ("10.1234/a", "identifier")
    one = {"url": "https://doi.org/10.2234/x", "distribution": [{"url": "https://doi.org/10.2234/X?download=1"}]}
    assert dc.item_doi("oai:x:1", one) == ("10.2234/x", "link")              # same DOI twice is still one
    two = {"url": "https://doi.org/10.2234/x", "sameAs": ["https://doi.org/10.3234/y"]}
    assert dc.item_doi("oai:x:1", two) == (None, "")                      # two DOIs: do not guess
    assert dc.item_doi("uuid-1", {"url": "https://example.org/a"}) == (None, "")


def test_dc3_missing_fields_respects_existing_values_and_the_date_column():
    assert dc.missing_fields({}, None) == ["datePublished", "author"]       # a publisher alone is never asked for
    assert dc.missing_fields({}, "2020-01-01") == ["author"]
    assert dc.missing_fields({"datePublished": "2020", "creator": [{"name": "A"}]}, None) == []


def test_dc4_projects_are_recognised():
    assert dc.is_project({"additionalType": "project"})
    assert dc.is_project({"@type": ["Dataset", "ResearchProject"]})
    assert not dc.is_project({"additionalType": "dataset", "@type": "Dataset"})


def test_dc5_crossref_work():
    w = {"DOI": "10.1038/nature12373", "issued": {"date-parts": [[2013, 7, 31]]}, "publisher": "Springer",
         "author": [{"family": "Kucsko", "given": "G."}, {"name": "The XYZ Consortium"}, {"family": "Maurer"},
                    {"family": "KUCSKO", "given": "G."}]}
    assert dc.crossref_fields(w) == {"datePublished": "2013-07-31", "publisher": "Springer",
                                     "author": ["Kucsko, G.", "Maurer"]}           # no consortium, no repeat
    assert dc.crossref_fields({"issued": {"date-parts": [[None]]}, "published": {"date-parts": [[2020, 5]]}}) == \
        {"datePublished": "2020-05"}
    assert dc.crossref_fields({"issued": {"date-parts": [[None]]}}) == {}


def test_dc6_datacite_attributes():
    a = {"publicationYear": 2021, "publisher": "Zenodo",
         "dates": [{"date": "2021-10-07", "dateType": "Issued"}, {"date": "2022-01-01", "dateType": "Updated"}],
         "creators": [{"name": "Pain, Jean-Christophe", "familyName": "Pain", "givenName": "Jean-Christophe"},
                      {"name": "Soil Lab", "nameType": "Organizational"},
                      {"name": "Wetta, Nadine", "nameType": "Personal"}]}
    assert dc.datacite_fields(a) == {"datePublished": "2021-10-07", "publisher": "Zenodo",
                                     "author": ["Pain, Jean-Christophe", "Wetta, Nadine"]}
    assert dc.datacite_fields({"publicationYear": 2019, "publisher": {"name": "PANGAEA"}}) == \
        {"datePublished": "2019", "publisher": "PANGAEA"}                        # DataCite publisher object form


def test_dc7_openaire_result_drops_organisations_and_repeats():
    r = {"publicationDate": "2021-10-07", "publisher": "Zenodo",
         "authors": [{"fullName": "Pain, Jean-Christophe", "name": "Jean-Christophe", "surname": "Pain"},
                     {"fullName": "European Environment Agency"}, {"fullName": "European Environment Agency"},
                     {"fullName": "Pain, J.-C.", "name": "Jean-Christophe", "surname": "Pain"}]}
    assert dc.openaire_fields(r) == {"datePublished": "2021-10-07", "publisher": "Zenodo",
                                     "author": ["Pain, Jean-Christophe"]}       # seen on EEA DOIs, 2026-12-18
    assert "author" not in dc.openaire_fields({"authors": [{"fullName": "European Environment Agency"}]})


def test_dc8_patch_adds_only_date_and_authors_as_schema_org():
    obj = {"name": "T", "datePublished": "1999"}
    new, added = dc.patch_object(obj, {"datePublished": "2020", "author": ["A, B"], "publisher": "P"},
                                 ["author", "publisher"])
    assert added == ["author"] and new["datePublished"] == "1999"
    assert new["author"] == [{"@type": "Person", "name": "A, B"}]
    assert "publisher" not in new                      # would become a record_organization link (Zenodo, Elsevier)
    assert obj == {"name": "T", "datePublished": "1999"}                          # the input is not changed


def test_dc9_cache_freshness():
    today = dt.date(2026, 12, 18)
    assert dc.is_fresh({"checked": "2026-12-01"}, today, 30)
    assert not dc.is_fresh({"checked": "2026-10-01"}, today, 30)
    assert not dc.is_fresh({"checked": "bad"}, today, 30) and not dc.is_fresh(None, today, 30)


def test_dc10_openaire_lookup_ignores_a_doi_shared_by_two_results(monkeypatch):
    body = {"results": [
        {"pids": [{"scheme": "doi", "value": "10.5234/a"}, {"scheme": "doi", "value": "10.5234/v1"}], "publicationDate": "2020"},
        {"pids": [{"scheme": "doi", "value": "10.5234/b"}, {"scheme": "doi", "value": "10.5234/v1"}], "publicationDate": "2021"},
    ]}
    monkeypatch.setattr(dc, "_get_json", lambda *a, **k: body)
    found, failed = dc.lookup("openaire", ["10.5234/a", "10.5234/v1"])
    assert found == {"10.5234/a": {"datePublished": "2020"}} and failed == set()     # 10.5234/v1 is ambiguous


def test_dc11_failed_request_marks_the_whole_batch(monkeypatch):
    monkeypatch.setattr(dc, "_get_json", lambda *a, **k: None)
    assert dc.lookup("crossref", ["10.1234/a", "10.1234/b"]) == ({}, {"10.1234/a", "10.1234/b"})


def test_dc12_batch_sizes_stay_within_the_api_limits():
    assert dc.BATCH["openaire"] <= 10                                             # OpenAIRE refuses more pids
    assert dc.BATCH["crossref"] <= 100 and dc.BATCH["datacite"] <= 100
    assert dc.BATCHABLE.match("10.1234/abc") and not dc.BATCHABLE.match('10.1234/a,b') and not dc.BATCHABLE.match("10.1234/a b")


def test_dc13_implausible_dates_are_dropped_so_the_next_source_can_answer():
    today = dt.date(2026, 12, 18)
    assert dc.plausible_date("2026-12-18", today) and dc.plausible_date("2026-12", today) and dc.plausible_date("1650", today)
    for bad in ("2565", "2027", "2026-12-19", "2027-01", "1499", "", "2020-1-1"):
        assert not dc.plausible_date(bad, today), bad                   # seen on dev: NRCT 2565, Mendeley 2027, DANS 2028
    assert dc.clean_fields({"datePublished": "2565", "author": ["A"]}) == {"author": ["A"]}


def test_dc14_item_key_doi_first_then_openaire_id_then_data_europa_uri():
    assert dc.item_key("10.1234/A", {}) == ("10.1234/a", "doi", "identifier")
    assert dc.item_key("50|od______2101::ff977db1b937672cacb911cd585de494", {}) == (
        "openaire:od______2101::ff977db1b937672cacb911cd585de494", "openaire", "identifier")
    assert dc.item_key("http://data.europa.eu/88u/dataset/2ac2dedc-55ee~~1", {}) == (
        "dataeuropa:2ac2dedc-55ee~~1", "dataeuropa", "identifier")
    oa_with_doi = {"url": "https://doi.org/10.2234/x"}            # a DOI link still wins over the OpenAIRE id
    assert dc.item_key("50|od______2101::ff977db1b937672cacb911cd585de494", oa_with_doi)[1] == "doi"
    for none in ("50|od______2101::short", "oai:dipot.ulb.ac.be:2013/393600", "http://data.europa.eu/88u/dataset/",
                 "https://data.europa.eu/data/datasets/x", "6b2256899748f40344a9e1c4"):
        assert dc.item_key(none, {}) == (None, "", ""), none


def test_dc15_data_europa_dataset_gives_issued_and_publisher_never_persons():
    res = {"issued": "2005-12-15T00:00:00+01:00", "modified": "2026-11-26",
           "publisher": {"type": "Organization", "name": "Databank Ondergrond Vlaanderen (DOV)"},
           "contact_point": [{"name": "Helpdesk"}]}
    assert dc.dataeuropa_fields(res) == {"datePublished": "2005-12-15", "publisher": "Databank Ondergrond Vlaanderen (DOV)"}
    assert dc.dataeuropa_fields({"modified": "2017-04-21"}) == {}      # modified is not a publication date
    assert dc.KIND_FIELDS["dataeuropa"] == ("datePublished",)          # so an item missing only authors is not asked


def test_dc16_a_date_column_without_a_year_counts_as_missing():
    assert dc.missing_fields({"author": ["A"]}, "Oct 31") == ["datePublished"]     # EU-FarmBook before 2026-12-18
    assert dc.missing_fields({"author": ["A"]}, "2023-10-31") == []
    assert dc.missing_fields({"author": ["A"]}, " 2023") == []


def test_dc17_openaire_id_lookup_matches_results_by_id(monkeypatch):
    seen = []
    body = {"results": [{"id": "od______2101::" + "a" * 32, "publicationDate": "2026-04-15",
                         "authors": [{"fullName": "Ferrari, Elena", "name": "Elena", "surname": "Ferrari"}]},
                        {"id": "other::" + "c" * 32, "publicationDate": "2001"}]}          # not asked: ignored
    monkeypatch.setattr(dc, "_get_json", lambda src, url, params: seen.append(params) or body)
    keys = ["openaire:od______2101::" + "a" * 32, "openaire:od______2101::" + "b" * 32]
    found, failed = dc.lookup("openaire_id", keys)
    assert found == {keys[0]: {"datePublished": "2026-04-15", "author": ["Ferrari, Elena"]}} and failed == set()
    assert [v for k, v in seen[0] if k == "id"] == ["od______2101::" + "a" * 32, "od______2101::" + "b" * 32]
    assert dc.BATCH["openaire_id"] <= 10 and dc._pace["openaire_id"] is dc._pace["openaire"]


class _Resp:
    def __init__(self, code, body=None):
        self.status_code, self._body = code, body

    def json(self):
        return self._body


def test_dc18_data_europa_404_is_an_answer_other_errors_are_retried_next_run(monkeypatch):
    replies = {"ok": _Resp(200, {"result": {"issued": "2018-11-20"}}), "gone": _Resp(404), "busy": _Resp(503, {})}
    urls = []
    monkeypatch.setattr(dc._session, "get", lambda url, **k: urls.append(url) or replies[url.rsplit("/", 1)[1].split("%")[0]])
    monkeypatch.setattr(dc, "_PACING", False)
    found, failed = dc.lookup("dataeuropa", ["dataeuropa:ok", "dataeuropa:gone", "dataeuropa:busy"])
    assert found == {"dataeuropa:ok": {"datePublished": "2018-11-20"}}
    assert failed == {"dataeuropa:busy"}                                # "gone" is neither: cached as answered
    assert urls[0].endswith("/ok")
