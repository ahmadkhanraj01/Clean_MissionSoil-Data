"""RL1 to RL8: step 44 matching logic (old record id -> new record id). No database."""
import importlib.util

import pytest

from tests.conftest import ROOT

pytestmark = pytest.mark.unit

_spec = importlib.util.spec_from_file_location("relink", ROOT / "Migration" / "relink_metadata_links.py")
relink = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(relink)


@pytest.mark.parametrize("raw, key", [
    ("https://doi.org/10.1016/J.Geoderma.2020.1", "10.1016/j.geoderma.2020.1"),
    ("http://dx.doi.org/10.1/abc", "10.1/abc"),
    ("doi.org/10.1/abc", "10.1/abc"),
    ("10.1/abc.", "10.1/abc"),
    ("  10.1/abc,; ", "10.1/abc"),
    ("8baf1f82-B7C6-419e-815c-4c652efb82d9", "8baf1f82-b7c6-419e-815c-4c652efb82d9"),
])
def test_rl1_norm_key_strips_doi_prefix_case_and_trailing_punctuation(raw, key):
    assert relink.norm_key(raw) == key


def test_rl2_exact_identifier_maps_old_id_to_new_id():
    m = relink.build_id_map([("old-a", "10.1/a")], [("new-a", "10.1/a")])
    assert m == {"old-a": ("new-a", "exact")}


def test_rl3_doi_url_matches_bare_doi_after_normalising():
    m = relink.build_id_map([("old-b", "https://doi.org/10.1/B.")], [("new-b", "10.1/b")])
    assert m == {"old-b": ("new-b", "normalized")}


def test_rl4_key_that_hits_two_new_records_is_ambiguous_and_not_mapped():
    m = relink.build_id_map([("old-c", "https://doi.org/10.1/c")], [("new-c1", "10.1/c"), ("new-c2", "10.1/C.")])
    assert m == {"old-c": (None, "ambiguous")}


def test_rl5_identifier_missing_from_new_records_is_no_match():
    assert relink.build_id_map([("old-d", "gone")], [("new-x", "other")]) == {"old-d": (None, "no match")}


def test_rl6_old_id_still_present_keeps_its_id():
    m = relink.build_id_map([("same", "10.1/s")], [("same", "10.1/s-renamed")])
    assert m == {"same": ("same", "same id")}


def test_rl7_exact_match_wins_over_a_normalized_one():
    # "10.1/e" exists exactly; "10.1/E" normalises to the same key, so the key alone would be ambiguous
    m = relink.build_id_map([("old-e", "10.1/e")], [("new-e", "10.1/e"), ("new-e2", "10.1/E")])
    assert m == {"old-e": ("new-e", "exact")}


def test_rl8_first_identifier_of_a_repeated_old_id_wins():
    # old rows come in priority order (backup.records before records_backup_* tables)
    m = relink.build_id_map([("old-f", "10.1/f"), ("old-f", "10.1/other")], [("new-f", "10.1/f"), ("new-o", "10.1/other")])
    assert m == {"old-f": ("new-f", "exact")}
