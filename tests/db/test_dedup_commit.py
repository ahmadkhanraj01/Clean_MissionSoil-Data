"""X10 and LG7: step 15 with a real commit re-points every link and leaves no orphans (seeded throwaway database)."""
import json
import subprocess
import sys

import pytest

from tests.db.test_cleaning_steps import q, run

pytestmark = pytest.mark.db
DETECT = "Augmentation/Cleanning-Scripts/detect_duplicates.py"
DEDUP = "Augmentation/Cleanning-Scripts/clean_and_deduplicate_kh_dev.py"


def test_x10_dedup_commit_merges_links_and_leaves_no_orphans(seeded, sandbox, offline_env):
    n_before = q(seeded, "SELECT count(*) FROM validate.records")[0][0]
    assert run(sandbox, offline_env, DETECT).returncode == 0
    groups = json.loads((sandbox / "data/detected_duplicates_for_review.json").read_text())
    removed_ids = {d["id"] for g in groups for d in g["duplicate_records_to_merge_and_remove"]}
    assert len(groups) == 10 and len(removed_ids) == 10

    r = run(sandbox, offline_env, DEDUP)                          # no --dry-run: a real commit
    assert r.returncode == 0, r.stdout[-1500:] + r.stderr[-1500:]
    assert q(seeded, "SELECT count(*) FROM validate.records")[0][0] == n_before - 10
    gone = q(seeded, "SELECT count(*) FROM validate.records WHERE id::text = ANY(%s)", list(removed_ids))
    assert gone[0][0] == 0

    orphans = q(seeded, """SELECT
        (SELECT count(*) FROM validate.record_source x WHERE NOT EXISTS (SELECT 1 FROM validate.records r WHERE r.id = x.record_id)),
        (SELECT count(*) FROM validate.record_subject x WHERE NOT EXISTS (SELECT 1 FROM validate.records r WHERE r.id = x.record_id)),
        (SELECT count(*) FROM validate.distributions x WHERE NOT EXISTS (SELECT 1 FROM validate.records r WHERE r.id = x.record_id))""")[0]
    assert orphans == (0, 0, 0)

    # seed pair 0 (ids ...100 and ...101): one record had source openaire + a file, the other zenodo + a subject.
    # The survivor must now carry both sources.
    srcs = q(seeded, """SELECT DISTINCT s.name FROM validate.record_source rs JOIN validate.sources s ON s.id = rs.source_id
                        JOIN validate.records r ON r.id = rs.record_id WHERE r.identifier LIKE '%5555/r1.0%'""")
    assert {s[0] for s in srcs} == {"openaire", "zenodo"}
    assert any("backup" in t for (t,) in q(seeded, "SELECT table_name FROM information_schema.tables WHERE table_schema='validate'"))


def test_lg7_recovery_rerun_changes_nothing(seeded, sandbox, offline_env, tmp_path):
    csv = tmp_path / "rec.csv"
    csv.write_text("identifier,language\nseed-lang-unknown,French\n")
    lang = "Augmentation/Cleanning-Scripts/clean_record_languages.py"
    assert run(sandbox, offline_env, lang, "--commit", "--recovered-csv", str(csv)).returncode == 0
    snap = q(seeded, "SELECT identifier, language FROM validate.records ORDER BY 1")
    r = run(sandbox, offline_env, lang, "--commit", "--recovered-csv", str(csv))
    assert r.returncode == 0, r.stdout[-800:]
    assert q(seeded, "SELECT identifier, language FROM validate.records ORDER BY 1") == snap


def _group(n, winner, loser, ident="x"):
    return {"group_id": n, "rules": ["R1 same DOI"],
            "recommended_winner_record": {"id": winner, "identifier": ident, "title": "t", "resource_type": "Publication"},
            "duplicate_records_to_merge_and_remove": [{"id": loser, "identifier": ident, "title": "t", "resource_type": "Publication"}],
            "proposed_resolution_summary": {"fields_enriched_from_duplicates": {}, "sources_merged": []}}


def _ids(pg, like):
    return [r[0] for r in q(pg, f"SELECT id::text FROM validate.records WHERE identifier ILIKE '{like}' ORDER BY identifier")]


def test_x9_a_failing_group_does_not_undo_the_good_groups_before_it(seeded, sandbox, offline_env):
    """Group 2 fails (it tries to fill a column that does not exist). Group 1, valid and earlier in the same batch, must stay merged."""
    a, b = _ids(seeded, "%5555/r1.0%"), _ids(seeded, "%5555/r1.1%")
    bad = _group(2, b[0], b[1])
    bad["proposed_resolution_summary"]["fields_enriched_from_duplicates"] = {"no_such_column": "x"}
    (sandbox / "data").mkdir(exist_ok=True)
    (sandbox / "data/detected_duplicates_for_review.json").write_text(json.dumps([_group(1, a[0], a[1]), bad]))
    r = run(sandbox, offline_env, DEDUP)
    assert "Error processing group 2" in r.stdout                  # the failure really happened
    gone = lambda i: q(seeded, "SELECT count(*) FROM validate.records WHERE id::text = %s", i)[0][0] == 0
    assert gone(a[1])                                              # group 1 was merged and kept
    assert not gone(b[1])                                          # group 2 failed and changed nothing
