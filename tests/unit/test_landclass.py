"""LC1 to LC9: step 45 (Augmentation/LandClass) logic. No database, no network."""
import json
import re
import sys

import pytest

from tests.conftest import ROOT

pytestmark = pytest.mark.unit
sys.path.insert(0, str(ROOT / "Augmentation" / "LandClass"))

import land_engine  # noqa: E402
from land_labels import ScoreCache, labels_from_scores, record_key  # noqa: E402
from land_taxonomy import (EXPLORE_THRESHOLD, GATE_THRESHOLD, MAX_LEVEL, TAXONOMIES, THRESHOLDS,  # noqa: E402
                           build_taxonomy, fingerprint, gate_key, load_hints, type_rows)


def test_lc1_labels_keep_the_deepest_selected_classes():
    scores = [(1, "B", "", "0.9"), (1, "C", "", "0.2"), (2, "B10", "B", "0.8"), (2, "B20", "B", "0.1"),
              (3, "B16", "B10", "0.9"), (3, "B11", "B10", "0.4")]
    assert labels_from_scores(scores, THRESHOLDS) == {
        "codes": ["B16"], "probabilities": ["B16=0.90"], "l1_codes": ["B"], "l2_codes": ["B10"],
        "l3_codes": ["B16"], "n_labels": 1}


def test_lc2_a_class_needs_its_parent_and_its_level_threshold():
    # C10 scores high but its parent C is under the Level 1 threshold (0.6); B stays the deepest label
    scores = [(1, "B", "", "0.6"), (1, "C", "", "0.59"), (2, "C10", "C", "0.95"), (2, "B10", "B", "0.49")]
    lab = labels_from_scores(scores, THRESHOLDS)
    assert lab["codes"] == ["B"] and lab["l1_codes"] == ["B"] and lab["l2_codes"] == []


def test_lc3_nothing_selected_gives_no_row_and_repeated_codes_keep_the_last_score():
    assert labels_from_scores([(1, "A", "", 0.1), (1, "B", "", 0.0)], THRESHOLDS) is None
    assert labels_from_scores([], THRESHOLDS) is None
    lab = labels_from_scores([(1, "B", "", "0.1"), (1, "B", "", "0.95")], THRESHOLDS)   # a resumed run scored B twice
    assert lab["codes"] == ["B"] and lab["probabilities"] == ["B=0.95"]


def test_lc4_several_branches_are_ordered_by_level_then_code():
    scores = [(1, "E", "", 0.9), (1, "B", "", 0.9), (2, "E10", "E", 0.9), (2, "B70", "B", 0.9), (3, "B76", "B70", 0.7)]
    lab = labels_from_scores(scores, THRESHOLDS)
    assert lab["codes"] == ["E10", "B76"] and lab["l1_codes"] == ["B", "E"] and lab["n_labels"] == 2


@pytest.mark.parametrize("rid, ident, key", [
    ("r1", "https://doi.org/10.1/ABC.", "10.1/abc"),
    ("r2", "oai:HAL:hal-1", "oai:hal:hal-1"),
    ("r3", None, "id:r3"),
    ("r4", "  ", "id:r4"),
])
def test_lc5_cache_key_is_the_normalised_identifier(rid, ident, key):
    assert record_key(rid, ident) == key


def test_lc6_fingerprints_match_the_october_run():
    """The settings, label hints and prompts are those of run 20261014-144936: its scores stay usable.
    A change to any of them changes the fingerprint, so every record would be classified (and paid) again."""
    hints = load_hints()
    fps = {k: fingerprint(k, hints, "mistral-small-latest", EXPLORE_THRESHOLD, MAX_LEVEL, gate_key(k, GATE_THRESHOLD))
           for k in TAXONOMIES}
    assert fps == {"landcover": "ccdf4718552b", "landuse": "91c1defb5a76"}


def test_lc7_type_lists_have_every_class_parents_first():
    for key, n in (("landcover", 99), ("landuse", 52)):
        rows = type_rows(key)
        assert len(rows) == n
        seen = set()
        for code, level, parent, name in rows:
            assert (parent is None) == (level == 1) and (parent is None or parent in seen), code
            seen.add(code)
    assert ("B16", 3, "B10", "Maize") in type_rows("landcover")
    tax = build_taxonomy("landcover")
    assert [n.code for n in tax.roots()] == list("ABCDEFGH")
    assert "Bx0" not in [n.code for n in tax.children("B")]          # photo-interpretation only: disabled


def test_lc8_score_cache_appends_new_keys_only_and_reloads(tmp_path):
    c = ScoreCache(tmp_path, "landcover", "fp")
    assert c.add([("k1", 1, "B", "", "0.9000"), ("k1", 2, "B10", "B", "0.8000")], "run-1") == 1
    assert c.add([("k1", 1, "B", "", "0.1000"), ("k2", 1, "A", "", "0.0000")], "run-2") == 1   # k1 kept
    again = ScoreCache(tmp_path, "landcover", "fp")
    assert len(again) == 2 and again.run_ids == {"k1": "run-1", "k2": "run-2"}
    assert sorted(again.get("k1")) == [(1, "B", "", "0.9000"), (2, "B10", "B", "0.8000")]


class _FakeResponse:
    status_code = 200
    ok = True
    headers = {}

    def __init__(self, content):
        self._body = {"choices": [{"message": {"content": json.dumps(content)}}],
                      "usage": {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12}}

    def json(self):
        return self._body


def _fake_post(calls):
    """Scores 0.9 for a class whose code is written as [CODE] in the record text, else 0.
    The land use gate answers 0.9 when the text contains [GATE]."""
    def post(url, headers=None, json=None, timeout=None):
        user = json["messages"][1]["content"]
        records = re.split(r"(?m)^Record \d+:\n", user)[1:]
        schema = json["response_format"]["json_schema"]["schema"]
        out = {}
        for i, text in enumerate(records):
            codes = schema["properties"][f"r{i + 1}"]["required"]
            out[f"r{i + 1}"] = {c: (0.9 if f"[{c}]" in text else 0.0) for c in codes}
        calls.append((codes, len(records)))
        return _FakeResponse(out)
    return post


def test_lc9_cascade_gate_and_single_child_pass_down(monkeypatch):
    calls = []
    monkeypatch.setattr(land_engine.requests, "post", _fake_post(calls))
    monkeypatch.setenv("MISTRAL_CONCURRENCY", "1")
    eng = land_engine.Engine(api_key="test")
    recs = [{"id": "maize", "title": "Maize [GATE] [U1] [U11] [U111]", "abstract": ""},
            {"id": "forestry", "title": "Timber [GATE] [U1] [U12]", "abstract": ""},
            {"id": "lab", "title": "Pot trial [U1] [U11]", "abstract": ""}]           # no [GATE]: blocked
    tax = build_taxonomy("landuse")
    scores = eng.classify(tax, recs, EXPLORE_THRESHOLD, MAX_LEVEL, (TAXONOMIES["landuse"]["gate"], GATE_THRESHOLD))
    by = {}
    for s in scores:
        by.setdefault(s.record_id, []).append((s.level, s.code, s.parent, s.prob))
    assert labels_from_scores(by["maize"], THRESHOLDS)["codes"] == ["U111"]
    forestry = labels_from_scores(by["forestry"], THRESHOLDS)
    assert forestry["codes"] == ["U120"] and forestry["l2_codes"] == ["U12"]     # U12's only child gets its score
    assert labels_from_scores(by["lab"], THRESHOLDS) is None
    assert all(p == 0.0 for lv, c, par, p in by["lab"]) and {c for _, c, _, _ in by["lab"]} == {"U1", "U2", "U3", "U4"}
    assert ["GATE"] in [c for c, _ in calls] and eng.calls == len(calls)


def test_lc9b_engine_without_a_key_refuses_to_start(monkeypatch):
    monkeypatch.setenv("MISTRAL_API_KEY", "")
    with pytest.raises(land_engine.MistralError, match="MISTRAL_API_KEY"):
        land_engine.Engine()
