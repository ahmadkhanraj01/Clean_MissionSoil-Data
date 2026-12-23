"""HF1, HF2, OG1-OG5: step 17 writes the whole catalogue to OGC_records.json, or keeps the old file. No network."""
import importlib.util
import json

import pytest
import requests

from tests.conftest import ROOT

pytestmark = pytest.mark.unit

# "Other" and records without a type were missed when step 17 asked for one type at a time.
CATALOGUE = [{"id": "a", "properties": {"type": "Dataset"}}, {"id": "b", "properties": {"type": "Other"}},
             {"id": "c", "properties": {}}, {"id": "d", "properties": {"type": "Report"}},
             {"id": "e", "properties": {"type": None}}]


@pytest.fixture
def fetch(monkeypatch, tmp_path):
    path = ROOT / "Augmentation/Resource_Types/fetch_soilwise_records.py"
    spec = importlib.util.spec_from_file_location("fetch_soilwise_records", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)
    monkeypatch.setattr(mod, "OUTPUT_FILE", str(tmp_path / "OGC_records.json"), raising=False)
    return mod


class Reply:
    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        pass

    def json(self):
        return self.payload


def serve(monkeypatch, fetch, records, matched=None, fail=lambda n, params: False):
    """Fake catalogue: 2 records per page. Returns the list of requests it received."""
    seen = []

    def get(url, params=None, **k):
        seen.append(params)
        if fail(len(seen), params):
            raise requests.ConnectionError("down")
        page = records[params["offset"]:params["offset"] + 2]
        return Reply({"numberMatched": len(records) if matched is None else matched,
                      "numberReturned": len(page), "features": page})
    monkeypatch.setattr(fetch.requests, "get", get)
    return seen


def saved(tmp_path):
    return json.loads((tmp_path / "OGC_records.json").read_text(encoding="utf-8"))


def refused(fetch, tmp_path):
    """The run must exit with an error and leave the old file, and nothing else, behind."""
    (tmp_path / "OGC_records.json").write_text("old complete file")
    with pytest.raises(SystemExit) as e:
        fetch.main()
    assert (tmp_path / "OGC_records.json").read_text() == "old complete file"
    assert [p.name for p in tmp_path.iterdir()] == ["OGC_records.json"]
    return str(e.value)


def test_og1_every_record_is_saved_in_the_layout_step_19_reads(fetch, monkeypatch, tmp_path):
    seen = serve(monkeypatch, fetch, CATALOGUE)
    fetch.main()
    assert saved(tmp_path)["features"] == CATALOGUE
    assert [p["offset"] for p in seen] == [0, 2, 4]
    assert not any("type" in p for p in seen)
    assert [p.name for p in tmp_path.iterdir()] == ["OGC_records.json"]


def test_hf1_failed_page_keeps_the_old_file_and_exits_1(fetch, monkeypatch, tmp_path):
    serve(monkeypatch, fetch, CATALOGUE, fail=lambda n, p: p["offset"] == 2)
    assert "2 of 5" in refused(fetch, tmp_path)


def test_hf2_one_hiccup_is_retried(fetch, monkeypatch, tmp_path):
    serve(monkeypatch, fetch, CATALOGUE, fail=lambda n, p: n == 2)
    fetch.main()
    assert len(saved(tmp_path)["features"]) == 5


def test_og2_pages_that_end_too_early_are_refused(fetch, monkeypatch, tmp_path):
    serve(monkeypatch, fetch, CATALOGUE, matched=9)
    assert "5 of 9" in refused(fetch, tmp_path)


def test_og3_empty_catalogue_is_refused(fetch, monkeypatch, tmp_path):
    serve(monkeypatch, fetch, [])
    assert "no records" in refused(fetch, tmp_path)


def test_og4_a_few_repeated_records_are_dropped_and_reported(fetch, monkeypatch, tmp_path, capsys):
    many = [{"id": str(i), "properties": {}} for i in range(199)]
    serve(monkeypatch, fetch, many + [many[0]])
    fetch.main()
    assert saved(tmp_path)["features"] == many
    assert "1 repeated" in capsys.readouterr().out


def test_og5_many_repeated_records_are_refused(fetch, monkeypatch, tmp_path):
    serve(monkeypatch, fetch, CATALOGUE[:2] * 3)      # a server that ignores the offset
    assert "2 of 6" in refused(fetch, tmp_path)
