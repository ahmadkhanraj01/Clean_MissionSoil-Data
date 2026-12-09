"""DD1 to DD12: duplicate finder (Augmentation/Cleanning-Scripts/detect_duplicates.py). No database."""
import datetime as dt
import importlib.util
import json

import pytest

from tests.conftest import ROOT

pytestmark = pytest.mark.unit


@pytest.fixture(scope="module")
def dd():
    spec = importlib.util.spec_from_file_location(
        "detect_duplicates", ROOT / "Augmentation/Cleanning-Scripts/detect_duplicates.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


TITLE = "Soil organic carbon in European croplands"


def rec(i, identifier, title=TITLE, rtype="Publication", year=2020, links=0, abstract="", **kw):
    r = dict(id=str(i), identifier=identifier, title=title, abstract=abstract, resource_type=rtype, url=None,
             license=None, language=None, thumbnail=None, publication_date=dt.date(year, 1, 1),
             links=links, sources=["s"])
    r.update(kw)
    return r


def ids(group):
    return {group["recommended_winner_record"]["id"],
            *(d["id"] for d in group["duplicate_records_to_merge_and_remove"])}


def test_dd1_doi_key_lowercases(dd):
    assert dd.doi_key("10.1234/ABC") == "10.1234/abc"


@pytest.mark.parametrize("s", ["https://doi.org/10.1234/abc.v2", "10.1234/abc/v3", "doi:10.1234/ABC"])
def test_dd2_prefix_and_version_removed(dd, s):
    assert dd.doi_key(s) == "10.1234/abc"


@pytest.mark.parametrize("s", ["oai:zenodo.org:14965583", "practice-abstract--25",
                               "3f2b8c1e-0000-4000-8000-000000000000", "", None])
def test_dd3_non_doi_is_none(dd, s):
    assert dd.doi_key(s) is None


def test_dd4_versioned_doi_pair_is_one_r1_group(dd):
    out, _ = dd.find_groups([rec(1, "10.6084/x.v1", title="a"), rec(2, "10.6084/x", title="b")])
    assert len(out) == 1 and out[0]["rules"] == ["R1 same DOI"]


def test_dd5_doi_plus_openaire_same_work_is_r2(dd):
    out, _ = dd.find_groups([rec(1, "10.1234/a"), rec(2, "oai:openaire:123")])
    assert len(out) == 1 and "R2 same title, type and year" in out[0]["rules"]


def test_dd6_series_of_different_dois_is_not_grouped(dd):
    assert dd.find_groups([rec(1, "10.5281/zenodo.1"), rec(2, "10.5281/zenodo.2")])[0] == []


@pytest.mark.parametrize("rtype", ["Practice Abstract", "Project", "Service", "Event"])
def test_dd7_skipped_types_never_group_by_title(dd, rtype):
    assert dd.find_groups([rec(1, "a-1", rtype=rtype), rec(2, "a-2", rtype=rtype)])[0] == []


def test_dd8_different_year_or_type_is_not_grouped(dd):
    assert dd.find_groups([rec(1, "a-1", year=2019), rec(2, "a-2", year=2020)])[0] == []
    assert dd.find_groups([rec(1, "a-1", rtype="Dataset"), rec(2, "a-2", rtype="Publication")])[0] == []


def test_dd9_short_title_is_not_grouped(dd):
    assert dd.find_groups([rec(1, "a-1", title="Soil data"), rec(2, "a-2", title="Soil data")])[0] == []


def test_dd10_winner_doi_then_links_then_abstract(dd):
    out, _ = dd.find_groups([rec(1, "oai:x", links=9, abstract="long" * 50), rec(2, "10.1234/a", links=0)])
    assert out[0]["recommended_winner_record"]["id"] == "2"           # DOI beats links
    out, _ = dd.find_groups([rec(1, "oai:x", links=1), rec(2, "oai:y", links=5)])
    assert out[0]["recommended_winner_record"]["id"] == "2"           # more links
    out, _ = dd.find_groups([rec(1, "oai:x", abstract="short"), rec(2, "oai:y", abstract="a longer abstract")])
    assert out[0]["recommended_winner_record"]["id"] == "2"           # longer abstract


def test_dd11_fill_only_empty_winner_columns_and_ignore_unknown_language(dd):
    win = rec(1, "10.1234/a", links=5, abstract="has text", url="http://keep", language=None)
    lose = rec(2, "oai:y", url="http://other", language="Unknown", license="CC-BY")
    out, _ = dd.find_groups([win, lose])
    fill = out[0]["proposed_resolution_summary"]["fields_enriched_from_duplicates"]
    assert fill == {"license": "CC-BY"}   # url already set, language "Unknown" ignored


def test_dd12_output_has_the_keys_the_dedup_script_reads(dd):
    out, rows = dd.find_groups([rec(1, "10.1234/a", links=2), rec(2, "oai:y")])
    g = out[0]
    assert {"group_id", "recommended_winner_record", "duplicate_records_to_merge_and_remove",
            "proposed_resolution_summary"} <= g.keys()
    assert g["recommended_winner_record"]["id"] == "1"
    assert [d["id"] for d in g["duplicate_records_to_merge_and_remove"]] == ["2"]
    assert {"fields_enriched_from_duplicates", "sources_merged"} <= g["proposed_resolution_summary"].keys()
    assert {r["role"] for r in rows} == {"winner", "remove"}


def test_dd13_main_reads_records_and_writes_both_files(dd, monkeypatch, tmp_path):
    """The CLI entry point: one query, then the JSON step 15 reads and the review CSV."""
    row = ("1", "10.1234/dup", "A soil title long enough to group", "a", "Publication", None,
           None, "English", None, dt.date(2020, 1, 1), 2, ["s"])
    row2 = ("2", "https://doi.org/10.1234/DUP.v2", "A soil title long enough to group", "b",
            "Publication", None, None, "English", None, dt.date(2020, 1, 1), 1, ["s"])

    class Cur:
        def execute(self, sql):
            assert "FROM validate.records" in sql

        def fetchall(self):
            return [row, row2]

    class Conn:
        def cursor(self):
            return Cur()

        def close(self):
            pass

    monkeypatch.setattr(dd, "get_connection", lambda: Conn())
    monkeypatch.setattr(dd, "default_schema", lambda: "validate")
    out = tmp_path / "groups.json"
    monkeypatch.setattr("sys.argv", ["detect_duplicates.py", "--out", str(out)])

    assert dd.main() == 0
    groups = json.loads(out.read_text())
    assert len(groups) == 1 and len(groups[0]["duplicate_records_to_merge_and_remove"]) == 1
    assert out.with_suffix(".csv").read_text().count("\n") == 3      # header + winner + remove
