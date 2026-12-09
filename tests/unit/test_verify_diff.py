"""VD1 to VD3 (and VD8): Augmentation/Backfill/cleanup/verify_diff.py, run on a temporary CSV."""
import csv
import subprocess
import sys

import pytest

from tests.conftest import ROOT

pytestmark = pytest.mark.unit
SCRIPT = ROOT / "Augmentation/Backfill/cleanup/verify_diff.py"
COLS = ["identifier", "target", "field", "before", "after"]


def run(tmp_path, rows):
    p = tmp_path / "diff.csv"
    with open(p, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=COLS)
        w.writeheader()
        for r in rows:
            w.writerow({"identifier": "id1", "target": "both", "field": "abstract", **r})
    r = subprocess.run([sys.executable, str(SCRIPT), str(p)], capture_output=True, text=True, cwd=ROOT)
    return r.returncode, r.stdout


def test_vd1_control_char_removal_is_not_text_loss(tmp_path):
    rc, out = run(tmp_path, [{"before": "Plant pro\x02teins and high\x02quality soil data", "after": "Plant proteins and highquality soil data"}])
    assert rc == 0 and "RESULT: PASS" in out


def test_vd2_joined_words_are_listed_as_info(tmp_path):
    rc, out = run(tmp_path, [{"before": "the 4CE\x02MED project", "after": "the 4CEMED project"}])
    assert rc == 0
    assert "words joined by deleting a control char (info, check a few): 1" in out
    assert "4CE + MED" in out


def test_vd3_real_loss_needs_review(tmp_path):
    before = "one two three four five six seven eight nine ten"
    rc, out = run(tmp_path, [{"before": before, "after": "one two three"}])
    assert rc == 1 and "NEEDS REVIEW" in out


def test_vd8_empty_csv_passes(tmp_path):
    rc, out = run(tmp_path, [])
    assert rc == 0 and "rows checked: 0" in out


def test_vd9_escaped_angle_brackets_in_attributes_are_not_text(tmp_path):
    # A wrapper <div> whose class contains [&amp;&gt;div:has(...)] used to leak
    # CSS class fragments ("div", "text-message", ...) after entity decoding.
    before = '<div class="x [&amp;&gt;div:has([data-answer=true])]">Keep this sentence.</div>'
    rc, out = run(tmp_path, [{"before": before, "after": "Keep this sentence."}])
    assert rc == 0 and "rows with possible text loss    : 0" in out


def test_vd10_subsup_join_and_jats_label_are_not_text_loss(tmp_path):
    # The cleaner joins CO<sub>2</sub> -> CO2 and drops <jats:title>Abstract</jats:title>;
    # the gate must compare both sides with the same rules, not report lost tokens.
    before = "<jats:title>Abstract</jats:title><jats:p>N<sub>2</sub>O and CO<sub>2</sub> fluxes.</jats:p>"
    rc, out = run(tmp_path, [{"before": before, "after": "N2O and CO2 fluxes."}])
    assert rc == 0 and "rows with possible text loss    : 0" in out


def test_vd4_residual_html_tag_fails(tmp_path):
    rc, out = run(tmp_path, [{"before": "a <b>bold</b> word", "after": "a <b>bold</b> word"}])
    assert rc == 1 and "residual HTML tags in 'after'   : 1" in out


def test_vd5_residual_double_space_fails(tmp_path):
    rc, out = run(tmp_path, [{"before": "a  b", "after": "a  b"}])
    assert rc == 1 and "residual multi-space in 'after' : 1" in out


def test_vd6_mojibake_introduced_by_cleanup_fails(tmp_path):
    rc, out = run(tmp_path, [{"before": "Itâ€™s fine", "after": "Itâ€™s â€™ fine"}])
    assert rc == 1 and "mojibake markers introduced     : 1" in out


def test_vd6b_pre_existing_mojibake_is_info_only(tmp_path):
    rc, out = run(tmp_path, [{"before": "Maria Ângela", "after": "Maria Ângela"}])
    assert rc == 0 and "pre-existing markers left alone : 1" in out


@pytest.mark.parametrize("target,field", [("column", "persons"), ("bogus", "title"), ("raw_metadata", "nonsense")])
def test_vd7_illegal_target_field_combination_fails(tmp_path, target, field):
    rc, out = run(tmp_path, [{"target": target, "field": field, "before": "a", "after": "a"}])
    assert rc == 1 and "invalid target/field combos     : 1" in out
