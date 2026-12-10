"""DS1 to DS5: duplicate distributions (common/distributions.py, step 10 reruns,
Augmentation/Cleanning-Scripts/dedupe_distributions.py) on the seeded throwaway database."""
import json
import uuid

import psycopg2
import pytest
from psycopg2.extras import execute_values

from common.distributions import INSERT_NEW_DISTRIBUTIONS_SQL
from tests.db.test_cleaning_steps import q, run

pytestmark = pytest.mark.db

DEDUPE = "Augmentation/Cleanning-Scripts/dedupe_distributions.py"
HARMONIZE = "Harmonize/harmonize_all_to_validate.py"


def any_record(pg):
    return q(pg, "SELECT id::text FROM validate.records ORDER BY identifier LIMIT 1")[0][0]


def insert(pg, rows, sql=INSERT_NEW_DISTRIBUTIONS_SQL):
    conn = psycopg2.connect(**pg)
    cur = conn.cursor()
    execute_values(cur, sql, rows)
    conn.commit()
    conn.close()


def dists(pg, rec):
    return q(pg, "SELECT name, format, access_url FROM validate.distributions WHERE record_id = %s ORDER BY 1, 2, 3", rec)


def test_ds1_insert_skips_links_the_record_already_has(seeded):
    rec = any_record(seeded)
    before = dists(seeded, rec)
    row = lambda name, fmt, url: (str(uuid.uuid4()), rec, name, fmt, url)
    insert(seeded, [row("Data Download", "URL", "https://example.org/a"),
                    row("Data Download", "URL", "https://example.org/a"),      # same call, same link
                    row("Data Download", None, "https://example.org/b")])
    insert(seeded, [row("Data Download", "URL", "https://example.org/a"),      # second run
                    row("Data Download", None, "https://example.org/b"),
                    row("Data Download", "TIFF", "https://example.org/a")])    # other format: a new row
    added = set(dists(seeded, rec)) - set(before)
    assert len(dists(seeded, rec)) - len(before) == 3
    assert added == {("Data Download", "TIFF", "https://example.org/a"),
                     ("Data Download", "URL", "https://example.org/a"),
                     ("Data Download", None, "https://example.org/b")}


def test_ds2_dedupe_dry_run_changes_nothing_apply_keeps_the_oldest_and_restore_undoes(seeded, sandbox, offline_env):
    rec = any_record(seeded)
    plain = "INSERT INTO validate.distributions (id, record_id, name, format, access_url) VALUES %s"
    insert(seeded, [(str(uuid.uuid4()), rec, "L", "HTML", "https://example.org/dup")], plain)
    first = q(seeded, "SELECT id::text FROM validate.distributions WHERE access_url = 'https://example.org/dup'")[0][0]
    insert(seeded, [(str(uuid.uuid4()), rec, "L", "HTML", "https://example.org/dup") for _ in range(2)]
           + [(str(uuid.uuid4()), rec, "L", "PDF", "https://example.org/dup")], plain)
    total = q(seeded, "SELECT count(*) FROM validate.distributions")[0][0]

    r = run(sandbox, offline_env, DEDUPE)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "duplicates to delete: 2" in r.stdout
    assert q(seeded, "SELECT count(*) FROM validate.distributions")[0][0] == total

    r = run(sandbox, offline_env, DEDUPE, "--apply")
    assert r.returncode == 0, r.stdout + r.stderr
    left = q(seeded, "SELECT id::text, format FROM validate.distributions "
                     "WHERE access_url = 'https://example.org/dup' ORDER BY format")
    assert [f for _, f in left] == ["HTML", "PDF"]          # one per format
    assert first in {i for i, _ in left}                    # the oldest row survives
    backup = next((sandbox / "data").glob("distributions_dedup_backup_*.csv"))

    r = run(sandbox, offline_env, DEDUPE, "--restore", str(backup), "--apply")
    assert r.returncode == 0, r.stdout + r.stderr
    assert q(seeded, "SELECT count(*) FROM validate.distributions")[0][0] == total


def test_ds3_dedupe_with_nothing_to_do(seeded, sandbox, offline_env):
    r = run(sandbox, offline_env, DEDUPE, "--apply")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "duplicates to delete: 0" in r.stdout


def test_ds4_rerunning_step_10_adds_no_duplicate_distributions(seeded, sandbox, offline_env):
    """Open issue 6: a rerun used to insert every record's distributions again."""
    doc = {"identifier": "10.4444/dist.rerun", "name": "Distribution rerun test", "@type": "Dataset",
           "distribution": [{"contentUrl": "https://example.org/data.csv", "encodingFormat": "text/csv"}],
           "url": "https://example.org/landing"}
    conn = psycopg2.connect(**seeded)
    conn.autocommit = True
    conn.cursor().execute(
        "INSERT INTO harvest.items (identifier, identifiertype, uri, resultobject, resulttype, hash, source, itemtype, title) "
        "VALUES (%s, 'doi', %s, %s, 'schema.org', md5(%s), 'seed', 'Dataset', %s)",
        (doc["identifier"], "https://doi.org/" + doc["identifier"], json.dumps(doc), doc["identifier"], doc["name"]))
    conn.close()

    counts = []
    for _ in range(2):
        r = run(sandbox, offline_env, HARMONIZE, "--source", "seed")
        assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
        counts.append(q(seeded, "SELECT count(*) FROM validate.distributions d JOIN validate.records r "
                                "ON r.id = d.record_id WHERE r.identifier = %s", doc["identifier"])[0][0])
    assert counts[0] >= 1
    assert counts[1] == counts[0]
    assert q(seeded, "SELECT count(*) - count(DISTINCT (record_id, access_url, name, coalesce(format, ''))) "
                     "FROM validate.distributions")[0][0] == 0
