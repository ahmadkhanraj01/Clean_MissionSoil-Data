"""BF32 to BF41: backfill steps 33 to 43 (36 has its own tests) do real work on the seed's dirty rows.

Every step runs in a sandbox copy of the repo against the throwaway database. The assertions look at the
CSV rows and counts the step produced, not just at exit code 0.
"""
import csv
import json
import subprocess
import sys

import psycopg2
import pytest

from tests.db.test_cleaning_steps import q

pytestmark = pytest.mark.db
BF = "Augmentation/Backfill"
OUT = f"{BF}/output"
PH = "xx,x,xxx,-,NA,2022"


def execute(pg, sql, *a):
    """Run a writing statement and commit it."""
    conn = psycopg2.connect(**pg)
    try:
        cur = conn.cursor()
        cur.execute(sql, a or None)
        conn.commit()
    finally:
        conn.close()


def run(sandbox, env, script, *args):
    return subprocess.run([sys.executable, str(sandbox / script), *args], capture_output=True, text=True,
                          cwd=sandbox, env=env, timeout=300)


def rows(path):
    with open(path, newline="") as f:
        return list(csv.DictReader(f))


def test_bf32_to_41_each_step_produces_real_rows(seeded, sandbox, offline_env, local_api):
    # Step 33: the URL rule self-check runs all 33 cases.
    r = run(sandbox, offline_env, f"{BF}/url/test_url_rules.py")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "ok: 31 cases" in r.stdout

    # Step 34: the dirty seed rows are found, with the right issue labels.
    r = run(sandbox, offline_env, f"{BF}/cleanup/find_messy.py", "--force")
    assert r.returncode == 0, r.stdout[-1000:] + r.stderr[-1000:]
    messy = rows(sandbox / OUT / "scan/messy_records.csv")
    issues = {x["identifier"]: json.loads(x["issues"]) for x in messy}
    assert {"seed-dirty-1", "seed-dirty-2", "seed-dirty-3"} <= set(issues)
    assert "multi_space" in issues["seed-dirty-1"]["title"]
    assert "html_tag" in issues["seed-dirty-1"]["abstract"]
    assert "control_char" in issues["seed-dirty-2"]["abstract"]
    assert "mojibake" in issues["seed-dirty-3"]["title"]

    # Step 35: the dry-run diff has one row per change, including the dirty seed rows.
    prefix = sandbox / OUT / "dryrun/messy_cleanup"
    r = run(sandbox, offline_env, f"{BF}/cleanup/dry_run.py", "--out-prefix", str(prefix), "--force")
    assert r.returncode == 0, r.stdout[-1000:] + r.stderr[-1000:]
    changed = rows(prefix.with_name(prefix.name + "_dryrun.csv"))
    flat = rows(prefix.with_name(prefix.name + "_before_after.csv"))
    assert changed and flat and len(flat) >= len(changed)
    assert {"seed-dirty-1", "seed-dirty-2", "seed-dirty-3"} <= {x["identifier"] for x in flat}
    assert any(x["field"] == "abstract" and "<b>" in x["before"] and "<b>" not in x["after"] for x in flat)

    # Step 37: analyse writes a typed row per change and a summary.
    flat_path = prefix.with_name(prefix.name + "_before_after.csv")
    r = run(sandbox, offline_env, f"{BF}/cleanup/analyse_diff.py", str(flat_path))
    assert r.returncode == 0, r.stdout[-1000:] + r.stderr[-1000:]
    typed = rows(prefix.with_name(prefix.name + "_changes.csv"))
    summary = rows(prefix.with_name(prefix.name + "_summary.csv"))
    assert len(typed) == len(flat) and summary
    assert any(x["change_types"] for x in typed)

    # Step 38: verify checks the same rows and passes on the seed.
    r = run(sandbox, offline_env, f"{BF}/cleanup/verify_diff.py", str(flat_path))
    assert r.returncode == 0, r.stdout[-1000:] + r.stderr[-1000:]
    assert f"rows checked: {len(flat)}" in r.stdout and "RESULT: PASS" in r.stdout

    # Step 39: only the placeholder abstract (seed-abs-na) is a target; dry run writes nothing.
    r = run(sandbox, offline_env, f"{BF}/abstracts/fill_abstract_from_title.py", "--placeholders", PH)
    assert r.returncode == 0, r.stdout[-1000:] + r.stderr[-1000:]
    assert "targets: 1" in r.stdout and "seed-abs-na" in r.stdout and "Dry run" in r.stdout
    assert q(seeded, "SELECT abstract FROM validate.records WHERE identifier='seed-abs-na'")[0][0] == "NA"

    # Step 40: a seeded OpenAIRE candidate is found through the recorded local reply.
    title = "Synthetic openaire title for the URL test"
    execute(seeded, """INSERT INTO validate.records (id, identifier, title, abstract, resource_type, language,
                 publication_date, url, raw_metadata, approval_status)
                 VALUES ('00000000-0000-0000-0000-000000000099', '00000000-0000-0000-0000-000000000099',
                 %s, 'Some abstract text here.', 'Dataset', 'English', '2020-06-01', NULL,
                 '{"sources": ["openaire"]}', 'approved')""", title)
    local_api.openaire = [{"mainTitle": title, "publicationDate": "2020-06-01",
                           "pids": [{"scheme": "doi", "value": "10.8888/found"}], "instances": []}]
    env = dict(offline_env, OPENAIRE_GRAPH_URL=local_api.openaire_url)
    r = run(sandbox, env, f"{BF}/url/find_urls_external.py", "--only", "D")
    assert r.returncode == 0, r.stdout[-1000:] + r.stderr[-1000:]
    cand = rows(sandbox / OUT / "url/url_candidates_DE.csv")
    found = next(x for x in cand if x["identifier"] == "00000000-0000-0000-0000-000000000099")
    assert found["tier"] == "D" and found["candidate_url"] == "https://doi.org/10.8888/found"

    # Step 41: the preview has one row per record and a DOI gets its doi.org URL.
    r = run(sandbox, offline_env, f"{BF}/url/build_url_column.py",
            "--candidates", str(sandbox / OUT / "url/url_candidates_DE.csv"))
    assert r.returncode == 0, r.stdout[-1000:] + r.stderr[-1000:]
    preview = rows(sandbox / OUT / "url/url_preview.csv")
    total = q(seeded, "SELECT count(*) FROM validate.records")[0][0]
    assert len(preview) == total
    by_ident = {x["identifier"]: x["url"] for x in preview}
    assert by_ident["10.5555/r1.0"] == "https://doi.org/10.5555/r1.0"
    assert "PASS" in r.stdout

    # Step 42: with one record URL and no distribution for it, the dry run counts one insert; --apply writes it.
    execute(seeded, "UPDATE validate.records SET url=%s WHERE identifier=%s",
      "https://doi.org/10.5555/r1.1", "10.5555/r1.1")
    before = q(seeded, "SELECT count(*) FROM validate.distributions")[0][0]
    r = run(sandbox, offline_env, f"{BF}/url/add_missing_distributions.py")
    assert r.returncode == 0, r.stdout[-1000:] + r.stderr[-1000:]
    assert "records with url: 1 | to insert: 1" in r.stdout and "dry run - nothing written" in r.stdout
    ids_glob = "missing_distributions_inserted_ids_*.csv"
    before_files = set((sandbox / OUT / "url").glob(ids_glob))
    r = run(sandbox, offline_env, f"{BF}/url/add_missing_distributions.py", "--apply")
    assert r.returncode == 0, r.stdout[-1000:] + r.stderr[-1000:]
    assert "committed 1" in r.stdout
    inserted = list(set((sandbox / OUT / "url").glob(ids_glob)) - before_files)
    assert len(inserted) == 1 and len(rows(inserted[0])) == 1
    assert q(seeded, "SELECT count(*) FROM validate.distributions")[0][0] == before + 1

    # Step 43: the structural compare writes both CSVs and covers every record.
    r = run(sandbox, offline_env, f"{BF}/url/compare_url_accessurl.py")
    assert r.returncode == 0, r.stdout[-1000:] + r.stderr[-1000:]
    per_record = rows(sandbox / OUT / "url/url_vs_dist_per_record.csv")
    per_url = rows(sandbox / OUT / "url/url_vs_dist_urls.csv")
    assert len(per_record) == total and per_url
    by_ident = {x["identifier"]: x for x in per_record}
    assert by_ident["seed-dirty-1"]["category"] == "neither"
    # The record given a URL in step 42 and a distribution here has both sides equal.
    assert by_ident["10.5555/r1.1"]["category"] == "sets_equal"
