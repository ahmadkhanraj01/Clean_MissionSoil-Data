"""SoilVoc 25 to 31 on the seeded throwaway database, with the real stage-only writers allowed on purpose.

Steps 26 and 27 have no dry-run mode, so the full dry run skips them and 29 and 31 fail there. Here they run for real,
but only in the disposable database (MSP_ALLOW_NON_STAGE=1 is the documented override of the stage guard).

The seed has three subjects that match real concepts in SoilVoc.ttl (two direct, one inside a longer keyword), so
steps 25, 28 and 29 build real rows instead of an empty file, and step 31 has real data to check.
"""
import csv
import subprocess
import sys

import pytest

from tests.db.test_cleaning_steps import q

pytestmark = pytest.mark.db
SV = "Augmentation/SoilVoc/07_populate_soilvoc_db/scripts"
SV06 = "Augmentation/SoilVoc/06_keyword_cleaning/scripts"
T07 = "Augmentation/SoilVoc/07_populate_soilvoc_db/outputs"


def step(sandbox, env, script, *args):
    return subprocess.run([sys.executable, str(sandbox / script), *args], capture_output=True, text=True,
                          cwd=sandbox, env=env, timeout=600)


def rows(path):
    with open(path, newline="") as f:
        return list(csv.DictReader(f))


def test_soilvoc_clean_review_build_links_and_check_do_real_work(seeded, sandbox, offline_env):
    env = dict(offline_env, MSP_ALLOW_NON_STAGE="1")
    r = step(sandbox, env, f"{SV}/create_soilvoc_tables.py")
    assert r.returncode == 0, r.stdout[-800:] + r.stderr[-800:]
    r = step(sandbox, env, f"{SV}/load_soilvoc.py")
    assert r.returncode == 0, r.stdout[-800:] + r.stderr[-800:]
    assert q(seeded, "SELECT count(*) FROM validate.soilvoc")[0][0] > 1000          # the real SoilVoc.ttl concepts

    # Step 24: clean the seeded subjects and find the real concepts.
    r = step(sandbox, env, f"{SV06}/clean_subjects.py", "--db", "1")
    assert r.returncode == 0, r.stdout[-800:] + r.stderr[-800:]
    cleaned = rows(sandbox / "Augmentation/SoilVoc/06_keyword_cleaning/outputs/subjects_cleaned.csv")
    by_label = {x["original_label"]: x for x in cleaned}
    assert by_label["soil erosion"]["status"] == "soilvoc"
    assert by_label["soil health"]["status"] == "soilvoc"
    assert by_label["sustainable soil management practices"]["status"] == "soilvoc-partial"

    # Step 25: the review of terms found inside a longer keyword now has rows.
    r = step(sandbox, env, f"{SV06}/review_inside_keywords.py")
    assert r.returncode == 0, r.stdout[-800:] + r.stderr[-800:]
    review = rows(sandbox / "Augmentation/SoilVoc/curation/inside_keyword_review.csv")
    assert any(x["keyword"] == "sustainable soil management practices" for x in review)

    env["MSP_READ_ONLY"] = "1"                                                      # the read-only steps, as in a dry run
    r = step(sandbox, env, f"{SV}/build_soilvoc_links.py")
    assert r.returncode == 0, r.stdout[-800:] + r.stderr[-800:]
    links = rows(sandbox / T07 / "dry_run_links.csv")
    # 'Soil' and 'soil' already matched the concept "soil"; the three new seed subjects add three more links.
    assert len(links) == 5, links
    assert {x["link_type"] for x in links} == {"exact", "inside"}
    assert {x["original_label"] for x in links} >= {
        "soil erosion", "soil health", "sustainable soil management practices"}

    # Step 29: the record-level file is built from those links, not empty.
    r = step(sandbox, env, f"{SV}/build_record_soilvoc.py")
    assert r.returncode == 0, r.stdout[-800:] + r.stderr[-800:]
    records = rows(sandbox / T07 / "dry_run_record_soilvoc.csv")
    assert len(records) == 5, records
    assert {x["record_id"] for x in records} == {
        "00000000-0000-0000-0000-000000000064",
        "00000000-0000-0000-0000-000000000065",
        "00000000-0000-0000-0000-000000000066",
        "00000000-0000-0000-0000-000000000067",
        "00000000-0000-0000-0000-000000000068",
    }
    assert {x["link_type"] for x in records} == {"exact", "inside"}

    # Step 31: the real vocabulary in the database matches the hierarchy JSON.
    r = step(sandbox, env, f"{SV}/check_soilvoc_vs_json.py")
    assert r.returncode == 0, r.stdout[-800:] + r.stderr[-800:]
    assert "MISMATCHES: none" in r.stdout
    assert q(seeded, "SELECT count(*) FROM validate.record_soilvoc")[0][0] == 0     # step 30 (the writer) was not run


def test_guard_blocks_the_writers_without_the_override(seeded, sandbox, offline_env):
    env = {k: v for k, v in offline_env.items() if k != "MSP_ALLOW_NON_STAGE"}
    r = step(sandbox, env, f"{SV}/create_soilvoc_tables.py")
    assert r.returncode != 0 and "stage only" in (r.stdout + r.stderr)


def test_build_record_soilvoc_with_no_matches_does_not_crash(seeded, sandbox, offline_env):
    env = dict(offline_env, MSP_ALLOW_NON_STAGE="1")
    for script in ("create_soilvoc_tables.py", "load_soilvoc.py"):
        assert step(sandbox, env, f"{SV}/{script}").returncode == 0
    # An empty link file is the no-match case: the header is still written.
    empty = sandbox / T07 / "empty_links.csv"
    empty.write_text("subject_id,original_label,part,link_type,soilvoc_uri,soilvoc_label,level,reviewed,records,note\n")
    env["MSP_READ_ONLY"] = "1"
    r = step(sandbox, env, f"{SV}/build_record_soilvoc.py", "--links", str(empty),
             "--out", str(sandbox / T07 / "empty_record_soilvoc.csv"))
    assert r.returncode == 0, r.stderr[-300:]
    assert rows(sandbox / T07 / "empty_record_soilvoc.csv") == []
