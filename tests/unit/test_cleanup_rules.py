"""CR1 to CR12 (cleanup_rules.py) and LG1 to LG5 (clean_record_languages.normalise). No database."""
import importlib.util
import json
import sys

import pytest

from tests.conftest import ROOT

pytestmark = pytest.mark.unit


@pytest.fixture(scope="module")
def cr():
    d = str(ROOT / "Augmentation/Backfill/cleanup")
    sys.path.insert(0, d)
    import cleanup_rules
    return cleanup_rules


@pytest.fixture(scope="module")
def lang():
    spec = importlib.util.spec_from_file_location("clean_record_languages",
                                                  ROOT / "Augmentation/Cleanning-Scripts/clean_record_languages.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def test_cr1_html_tags_and_double_escaped_entities_removed(cr):
    assert cr.clean_plain_text("Some <b>bold</b> text", do_html=True) == "Some bold text"
    out = cr.clean_plain_text("CO&amp;lt;sub&amp;gt;2&amp;lt;/sub&amp;gt; in soil", do_html=True)
    assert "<" not in out and ">" not in out
    # sub/sup mark characters inside a word: no space may be left behind
    # (mirrors clean_html_only, so verify_diff cannot report N2O as lost).
    assert cr.clean_plain_text("N<sub>2</sub>O and [CO<sub>2</sub>]", do_html=True) == "N2O and [CO2]"
    assert out == "CO2 in soil"


def test_cr1b_html_not_touched_when_not_requested(cr):
    assert cr.clean_plain_text("a <b>b</b>", do_html=False) == "a <b>b</b>"


def test_cr2_runs_of_spaces_collapse(cr):
    assert cr.clean_plain_text("a   b \t\t c  ") == "a b c"


@pytest.mark.parametrize("bad,good", [("Itâ€™s", "It’s"), ("Danmark Ã¸", "Danmark ø")])
def test_cr3_mojibake_repaired(cr, bad, good):
    assert cr.fix_mojibake(bad) == good


def test_cr4_legitimate_accented_name_is_left_alone(cr):
    assert cr.clean_plain_text("Maria Ângela Silva") == "Maria Ângela Silva"


def test_cr5_control_characters_detected(cr):
    assert cr.CONTROL_RE.search("pro\x02teins") and not cr.CONTROL_RE.search("plain text\n")


def test_cr6_edge_pipes_trimmed_inner_kept(cr):
    assert cr.strip_edge_pipes("|| Name ||") == "Name"
    assert cr.strip_edge_pipes("A | B") == "A | B"


def test_cr7_stray_backslash_quote_unescaped(cr):
    assert cr.unescape_stray('say \\"hi\\"') == 'say "hi"'


@pytest.mark.parametrize("text", ["Plain <i>x</i> &amp; y   z", "Itâ€™s   <b>fine</b>", "|| a ||  b", "Maria Ângela"])
def test_cr10_cleaning_twice_equals_once(cr, text):
    once = cr.clean_plain_text(text, do_html=True)
    assert cr.clean_plain_text(once, do_html=True) == once


def test_cr12_clean_value_returns_equal_and_no_change_flag(cr):
    assert cr.clean_plain_text("Already clean text.", do_html=True) == "Already clean text."
    out, changed = cr.clean_list_plain(["Clean Name", "Other"])
    assert out == ["Clean Name", "Other"] and changed is False


def test_list_placeholders_are_dropped_and_flagged(cr):
    out, changed = cr.clean_list_plain(["|", "", "Real", " || "])
    assert out == ["Real"] and changed is True


@pytest.mark.parametrize("raw", ["en", "eng", "enc", "EN", " English ", "english"])
def test_lg1_lg3_english_variants(lang, raw):
    assert lang.normalise(raw) == "English"


@pytest.mark.parametrize("raw,want", [("fr", "French"), ("fra", "French"), ("de", "German"), ("deu", "German"),
                                      ("http://publications.europa.eu/resource/authority/language/DEU", "German")])
def test_lg2_codes_to_names(lang, raw, want):
    assert lang.normalise(raw) == want


@pytest.mark.parametrize("raw", [None, "", "  ", "null", "NULL", "zzz", "Klingon"])
def test_lg4_empty_or_unknown_becomes_unknown(lang, raw):
    assert lang.normalise(raw) == "Unknown"


def test_lg5_running_twice_is_stable_the_original_sql_bug(lang):
    for raw in ["en", "fr", "German", "xx", None]:
        once = lang.normalise(raw)
        assert lang.normalise(once) == once
    assert lang.normalise("English") == "English"      # the SQL used to turn this into Unknown


def test_cr8_url_encoded_text_is_flagged_not_rewritten(cr):
    assert "url_encoded" in cr.scan_text("see http://x.org/a%20b")
    assert cr.clean_plain_text("a%20b") == "a%20b"              # the text cleaner leaves it for a person to decide


def test_cr9_emoji_removed_and_flags_kept_apart_from_arrows(cr):
    assert cr.clean_plain_text("Soil \U0001F331 health") == "Soil health"
    assert cr.strip_emoji("a → b") == "a → b"                   # arrows are not emoji


def test_cr13_scan_text_ignores_empty_and_non_strings(cr):
    assert cr.scan_text("") == [] and cr.scan_text(None) == [] and cr.scan_text(3) == []


def test_cr14_clean_list_html_keeps_non_strings_and_flags_a_change(cr):
    out, changed = cr.clean_list_html([1, "<b>x</b>", "clean"])
    assert out == [1, "x", "clean"] and changed is True
    assert cr.clean_list_html([1, "clean"]) == ([1, "clean"], False)


def test_cr15_clean_json_list_handles_bad_json_and_placeholders(cr):
    raw = [1, "not json", "[1, 2]", '{"person": " A ", "organization": "|"}']
    out, changed = cr.clean_json_list(raw)
    assert out[:3] == [1, "not json", "[1, 2]"] and changed is True
    obj = json.loads(out[3])
    assert obj["person"] == "A" and obj["organization"] == ""
    clean = '{"person": "Clean"}'
    assert cr.clean_json_list([clean]) == ([clean], False)


# --- clean_html_only(): the focused title/abstract HTML cleaner (clean_html_text.py) ---

def test_cr16_html_only_strips_inline_and_block_tags(cr):
    assert cr.clean_html_only(
        "<b>A hybrid </b><b><i>in situ</i></b><b> and on-screen survey</b>"
    ) == "A hybrid in situ and on-screen survey"
    assert cr.clean_html_only(
        "Climate, CO                     <sub>2</sub>                     and humans"
    ) == "Climate, CO2 and humans"
    assert cr.clean_html_only(
        "<jats:title>Abstract</jats:title><jats:p>Lakes are important.</jats:p>"
    ) == "Lakes are important."
    assert cr.clean_html_only(
        "<jats:sec><jats:title/><jats:p>Microbes matter.</jats:p></jats:sec>"
    ) == "Microbes matter."
    assert cr.clean_html_only(
        "N<sub>2</sub>O and [CO<sub>2</sub>] fluxes"
    ) == "N2O and [CO2] fluxes"
    assert cr.clean_html_only(
        '<jats:styled-content style="fixed-case">IPCC</jats:styled-content> report'
    ) == "IPCC report"


def test_cr17_html_only_decodes_entities_and_double_escaped_markup(cr):
    assert cr.clean_html_only("&lt;p&gt;Hello &amp;amp; goodbye&lt;/p&gt;") == "Hello & goodbye"
    assert cr.clean_html_only("CO&amp;lt;sub&amp;gt;2&amp;lt;/sub&amp;gt; in soil") == "CO2 in soil"
    assert cr.clean_html_only(
        "&lt;jats:title&gt;Abstract&lt;/jats:title&gt;&lt;p&gt;Text&lt;/p&gt;"
    ) == "Text"


def test_cr18_html_only_repairs_mojibake_surfaced_by_entity_decoding(cr):
    assert cr.clean_html_only("15&acirc;&euro;&ldquo;30 cm") == "15–30 cm"


def test_cr19_html_only_is_idempotent_and_leaves_plain_text_alone(cr):
    for text in ("Already clean text.", "p < 0.05 is not a tag", "<b>x</b> &amp; y   z"):
        once = cr.clean_html_only(text)
        assert cr.clean_html_only(once) == once
    assert cr.clean_html_only("p < 0.05 is not a tag") == "p < 0.05 is not a tag"
    assert cr.has_html_markup("<b>x</b>") is True
    assert cr.has_html_markup("&lt;p&gt;x&lt;/p&gt;") is True
    assert cr.has_html_markup("plain text") is False
