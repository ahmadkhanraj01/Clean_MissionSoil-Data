"""HF1, HF2: step 17 must not replace a complete file by a partial download. No network."""
import importlib.util
import json

import pytest
import requests

from tests.conftest import ROOT

pytestmark = pytest.mark.unit


@pytest.fixture
def fetch(monkeypatch, tmp_path):
    path = ROOT / "Augmentation/Resource_Types/fetch_soilwise_records.py"
    spec = importlib.util.spec_from_file_location("fetch_soilwise_records", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)
    monkeypatch.setattr(mod, "RECORD_TYPES", ["Bad", "Good"])
    monkeypatch.setattr(mod, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(mod.fetch_records_for_type, "__defaults__", (str(tmp_path),))
    return mod


class Reply:
    def __init__(self, params):
        self.params = params

    def raise_for_status(self):
        pass

    def json(self):
        return {"numberMatched": 2, "numberReturned": 1, "features": [{"id": self.params["offset"]}]}


def test_hf1_failed_page_keeps_the_old_file_and_exits_1(fetch, monkeypatch, tmp_path, capsys):
    (tmp_path / "Bad_records.json").write_text("old complete file")

    def get(url, params=None, **k):
        if params["type"] == "Bad" and params["offset"] == 1:
            raise requests.ConnectionError("down")
        return Reply(params)
    monkeypatch.setattr(fetch.requests, "get", get)
    with pytest.raises(SystemExit) as e:
        fetch.fetch_all_configured_types()
    assert "1 of 2 types" in str(e.value) and "Bad" in str(e.value)
    assert (tmp_path / "Bad_records.json").read_text() == "old complete file"
    assert json.loads((tmp_path / "Good_records.json").read_text())["total_records"] == 2     # the others still ran
    assert "completed successfully" not in capsys.readouterr().out


def test_hf2_one_hiccup_is_retried(fetch, monkeypatch, tmp_path):
    calls = []

    def get(url, params=None, **k):
        calls.append(1)
        if len(calls) == 2:
            raise requests.ConnectionError("hiccup")
        return Reply(params)
    monkeypatch.setattr(fetch.requests, "get", get)
    fetch.fetch_all_configured_types()
    assert json.loads((tmp_path / "Bad_records.json").read_text())["total_records"] == 2
