"""LG6 to LG8, SB1, SB8, AB1 to AB4, X7: the writing clean steps on the seeded throwaway database (sandbox copy)."""
import subprocess
import time
import sys

import psycopg2
import pytest

pytestmark = pytest.mark.db


def run(sandbox, env, script, *args):
    return subprocess.run([sys.executable, str(sandbox / script), *args], capture_output=True, text=True,
                          cwd=sandbox, env=env, timeout=300)


def q(pg, sql, *a):
    conn = psycopg2.connect(**pg)
    cur = conn.cursor()
    cur.execute(sql, a or None)
    rows = cur.fetchall()
    conn.close()
    return rows


def tables(pg):
    return {r[0] for r in q(pg, "SELECT table_name FROM information_schema.tables WHERE table_schema='validate'")}


LANG = "Augmentation/Cleanning-Scripts/clean_record_languages.py"
SUBJ = "Augmentation/Cleanning-Scripts/clean_stage_subjects.py"
ABS = "Augmentation/Backfill/abstracts/fill_abstract_from_title.py"


def test_lg8_language_dry_run_writes_nothing_and_makes_no_backup(seeded, sandbox, offline_env):
    before_tables, before = tables(seeded), q(seeded, "SELECT identifier, language FROM validate.records ORDER BY 1")
    r = run(sandbox, offline_env, LANG)
    assert r.returncode == 0, r.stdout + r.stderr
    assert q(seeded, "SELECT identifier, language FROM validate.records ORDER BY 1") == before
    assert tables(seeded) == before_tables


def test_lg_commit_normalises_makes_backup_and_is_stable(seeded, sandbox, offline_env):
    r = run(sandbox, offline_env, LANG, "--commit")
    assert r.returncode == 0, r.stdout + r.stderr
    langs = dict(q(seeded, "SELECT identifier, language FROM validate.records WHERE identifier LIKE 'seed-lang-%'"))
    assert langs == {"seed-lang-en": "English", "seed-lang-unknown": "Unknown"}
    assert any("backup" in t for t in tables(seeded))                     # X7 backup before the first write
    snap = q(seeded, "SELECT identifier, language FROM validate.records ORDER BY 1")
    assert run(sandbox, offline_env, LANG, "--commit").returncode == 0
    assert q(seeded, "SELECT identifier, language FROM validate.records ORDER BY 1") == snap   # LG5 second run changes nothing


def test_lg6_recovery_fills_only_unknown_rows(seeded, sandbox, offline_env, tmp_path):
    csv = tmp_path / "rec.csv"
    csv.write_text("identifier,language\nseed-lang-unknown,French\nseed-lang-en,German\n")
    r = run(sandbox, offline_env, LANG, "--commit", "--recovered-csv", str(csv))
    assert r.returncode == 0, r.stdout + r.stderr
    langs = dict(q(seeded, "SELECT identifier, language FROM validate.records WHERE identifier LIKE 'seed-lang-%'"))
    assert langs == {"seed-lang-en": "English", "seed-lang-unknown": "French"}      # English row not overwritten


def test_sb8_subjects_dry_run_writes_nothing(seeded, sandbox, offline_env):
    before_tables = tables(seeded)
    before = q(seeded, "SELECT label FROM validate.subjects ORDER BY 1")
    r = run(sandbox, offline_env, SUBJ)
    assert r.returncode == 0, r.stdout + r.stderr
    assert q(seeded, "SELECT label FROM validate.subjects ORDER BY 1") == before and tables(seeded) == before_tables


def test_sb_commit_makes_backup_first(seeded, sandbox, offline_env):
    r = run(sandbox, offline_env, SUBJ, "--commit")
    assert r.returncode == 0, r.stdout + r.stderr
    assert any("backup" in t for t in tables(seeded))                       # X7


def test_sb1_four_per_1000_label_is_kept(seeded, sandbox, offline_env):
    run(sandbox, offline_env, SUBJ, "--commit")
    labels = [r[0] for r in q(seeded, "SELECT label FROM validate.subjects")]
    assert any(l.startswith("4 per 1000") for l in labels)


def test_ab1_ab2_placeholder_abstract_filled_real_one_kept(seeded, sandbox, offline_env, tmp_path):
    ph = "xx,x,xxx,-,NA,2022"
    r = run(sandbox, offline_env, ABS, "--placeholders", ph, "--apply", "--backup", str(tmp_path / "b.jsonl"))
    assert r.returncode == 0, r.stdout + r.stderr
    rows = dict(q(seeded, "SELECT identifier, abstract FROM validate.records"))
    assert rows["seed-abs-na"] == "Title that can fill an empty abstract"      # AB1
    assert rows["seed-lang-en"] == "abc def"                                   # AB2 real abstract untouched
    assert (tmp_path / "b.jsonl").exists()


def test_ab_dry_run_writes_nothing(seeded, sandbox, offline_env):
    before = q(seeded, "SELECT identifier, abstract FROM validate.records ORDER BY 1")
    r = run(sandbox, offline_env, ABS, "--placeholders", "xx,x,xxx,-,NA,2022")
    assert r.returncode == 0, r.stdout + r.stderr
    assert q(seeded, "SELECT identifier, abstract FROM validate.records ORDER BY 1") == before


OGC = "Augmentation/Resource_Types/update_resource_types_from_ogc.py"


def _ogc_csv(tmp_path):
    p = tmp_path / "ogc.csv"
    p.write_text("identifier,correct_side,correct_type\n10.7777/seed.url,ogc,Dataset\nseed-lang-en,msp,Report\n")
    return p


def test_rt7_ogc_update_dry_run_applies_nothing_and_rolls_back(seeded, sandbox, offline_env, tmp_path):
    before_tables = tables(seeded)
    r = run(sandbox, offline_env, OGC, "--csv", str(_ogc_csv(tmp_path)))
    assert r.returncode == 0, r.stdout[-1500:] + r.stderr[-1500:]
    assert q(seeded, "SELECT resource_type FROM validate.records WHERE identifier='10.7777/seed.url'") == [("Publication",)]
    assert tables(seeded) == before_tables                                  # X9: the UPDATE ran and was rolled back


def test_rt8_ogc_update_execute_makes_backup_then_updates_only_ogc_rows(seeded, sandbox, offline_env, tmp_path):
    r = run(sandbox, offline_env, OGC, "--csv", str(_ogc_csv(tmp_path)), "--execute")
    assert r.returncode == 0, r.stdout[-1500:] + r.stderr[-1500:]
    assert any(t.startswith("records_backup_ogc_types_") for t in tables(seeded))
    assert q(seeded, "SELECT resource_type FROM validate.records WHERE identifier='10.7777/seed.url'") == [("Dataset",)]
    assert q(seeded, "SELECT resource_type FROM validate.records WHERE identifier='seed-lang-en'") == [("Publication",)]   # side 'msp': untouched
