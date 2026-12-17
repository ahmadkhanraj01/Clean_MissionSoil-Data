"""RL20 to RL25: step 44 (Migration/relink_metadata_links.py) on the throwaway database.

The test builds its own small `metadata` and `metadata_backup_<ts>` schemas: the state step 43 leaves
behind when the records got new ids. Synthetic rows only.
"""
import subprocess
import sys

import psycopg2
import pytest

from tests.conftest import ROOT

pytestmark = pytest.mark.db

SCRIPT = ROOT / "Migration" / "relink_metadata_links.py"
BK = "metadata_backup_20991231_000000"

# old ids (in the backup) and new ids (in metadata.records)
OLD_A, OLD_B, OLD_C, OLD_D, OLD_E = (f"00000000-0000-0000-0000-00000000000{i}" for i in range(1, 6))
NEW_A, NEW_B = "10000000-0000-0000-0000-000000000001", "10000000-0000-0000-0000-000000000002"
SAME_D = OLD_D                                     # a record whose id did not change
EV1, EV2, EV3, EV4 = (f"20000000-0000-0000-0000-00000000000{i}" for i in range(1, 5))

TABLES = """
CREATE TABLE {s}.records (id uuid PRIMARY KEY, identifier text NOT NULL);
CREATE TABLE {s}.record_landcover (record_id uuid PRIMARY KEY {fk} ON DELETE CASCADE, codes text[] NOT NULL,
    probabilities real[] NOT NULL, n_labels smallint NOT NULL, run_id text NOT NULL,
    classified_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE {s}.record_landuse (LIKE {s}.record_landcover INCLUDING ALL);
CREATE TABLE {s}.recommendation_events (id uuid PRIMARY KEY, visitor_id uuid NOT NULL, event_type text NOT NULL,
    record_id uuid {fk} ON DELETE SET NULL, created_at timestamptz NOT NULL DEFAULT now());
"""


def setup_state(pg):
    conn = psycopg2.connect(**pg)
    conn.autocommit = True
    cur = conn.cursor()
    cur.execute(f"DROP SCHEMA IF EXISTS metadata CASCADE; DROP SCHEMA IF EXISTS {BK} CASCADE;"
                f"CREATE SCHEMA metadata; CREATE SCHEMA {BK};")
    cur.execute(TABLES.format(s=BK, fk=f"REFERENCES {BK}.records(id)"))
    cur.execute(TABLES.format(s="metadata", fk="REFERENCES metadata.records(id)"))
    cur.execute("ALTER TABLE metadata.record_landuse ADD FOREIGN KEY (record_id) REFERENCES metadata.records(id)")
    # old records: A exact, B DOI url -> bare DOI, C gone, D same id
    cur.execute(f"""INSERT INTO {BK}.records VALUES
        ('{OLD_A}', 'seed-relink-a'), ('{OLD_B}', 'https://doi.org/10.9/Relink.B'),
        ('{OLD_C}', 'seed-relink-gone'), ('{OLD_D}', 'seed-relink-d')""")
    # an older snapshot that only knows record E (step 43 never had it in metadata.records)
    cur.execute(f"CREATE TABLE {BK}.records_backup_20260101_000000 (id uuid, identifier text)")
    cur.execute(f"INSERT INTO {BK}.records_backup_20260101_000000 VALUES ('{OLD_E}', 'seed-relink-e')")
    cur.execute(f"""INSERT INTO metadata.records VALUES
        ('{NEW_A}', 'seed-relink-a'), ('{NEW_B}', '10.9/relink.b'), ('{SAME_D}', 'seed-relink-d'),
        ('30000000-0000-0000-0000-000000000005', 'seed-relink-e')""")
    for t in ("record_landcover", "record_landuse"):
        cur.execute(f"""INSERT INTO {BK}.{t} (record_id, codes, probabilities, n_labels, run_id) VALUES
            ('{OLD_A}', '{{A1}}', '{{0.9}}', 1, 'r1'), ('{OLD_B}', '{{B1}}', '{{0.8}}', 1, 'r1'),
            ('{OLD_C}', '{{C1}}', '{{0.7}}', 1, 'r1'), ('{OLD_D}', '{{D1}}', '{{0.6}}', 1, 'r1')""")
        # step 43 already carried D (its id still exists)
        cur.execute(f"INSERT INTO metadata.{t} SELECT * FROM {BK}.{t} WHERE record_id = '{OLD_D}'")
    # E's link only exists in the snapshot-era backup data
    cur.execute(f"ALTER TABLE {BK}.record_landcover DROP CONSTRAINT record_landcover_record_id_fkey")
    cur.execute(f"""INSERT INTO {BK}.record_landcover (record_id, codes, probabilities, n_labels, run_id)
                    VALUES ('{OLD_E}', '{{E1}}', '{{0.5}}', 1, 'r1')""")
    cur.execute(f"""INSERT INTO {BK}.recommendation_events (id, visitor_id, event_type, record_id) VALUES
        ('{EV1}', '{EV1}', 'click', '{OLD_A}'), ('{EV2}', '{EV2}', 'click', '{OLD_C}'),
        ('{EV3}', '{EV3}', 'search', NULL),       ('{EV4}', '{EV4}', 'click', '{OLD_B}')""")
    # step 43 carried EV1..EV3 with the gone reference set to NULL; EV4 is missing from metadata entirely
    cur.execute(f"""INSERT INTO metadata.recommendation_events (id, visitor_id, event_type, record_id)
                    SELECT id, visitor_id, event_type, NULL FROM {BK}.recommendation_events WHERE id <> '{EV4}'""")
    conn.close()


def state(pg):
    conn = psycopg2.connect(**pg)
    cur = conn.cursor()
    out = {}
    for t in ("record_landcover", "record_landuse"):
        cur.execute(f"SELECT record_id::text, codes FROM metadata.{t} ORDER BY codes")
        out[t] = cur.fetchall()
    cur.execute("SELECT id::text, record_id::text FROM metadata.recommendation_events ORDER BY id")
    out["recommendation_events"] = cur.fetchall()
    conn.close()
    return out


def run(env, *args):
    return subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True, text=True,
                          cwd=ROOT, env=env, timeout=120)


@pytest.fixture
def relink_db(pg, pg_env):
    setup_state(pg)
    yield pg
    conn = psycopg2.connect(**pg)
    conn.autocommit = True
    conn.cursor().execute(f"DROP SCHEMA IF EXISTS metadata CASCADE; DROP SCHEMA IF EXISTS {BK} CASCADE;")
    conn.close()


def test_rl20_dry_run_changes_nothing(relink_db, pg_env):
    before = state(relink_db)
    r = run(pg_env)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "DRY RUN" in r.stdout
    assert state(relink_db) == before


def test_rl21_commit_relinks_land_tables_by_identifier(relink_db, pg_env):
    r = run(pg_env, "--commit")
    assert r.returncode == 0, r.stdout + r.stderr
    s = state(relink_db)
    want = [(NEW_A, ["A1"]), (NEW_B, ["B1"]), (SAME_D, ["D1"])]
    assert s["record_landuse"] == want                     # C is gone: not linked
    assert s["record_landcover"] == want + [("30000000-0000-0000-0000-000000000005", ["E1"])]   # E via records_backup_*


def test_rl22_commit_fills_null_event_links_and_adds_missing_events(relink_db, pg_env):
    assert run(pg_env, "--commit").returncode == 0
    assert state(relink_db)["recommendation_events"] == [
        (EV1, NEW_A),        # NULL -> relinked
        (EV2, None),         # its record is gone: stays NULL
        (EV3, None),         # never had a record
        (EV4, NEW_B),        # was missing from metadata: added and linked
    ]


def test_rl23_second_commit_changes_nothing(relink_db, pg_env):
    assert run(pg_env, "--commit").returncode == 0
    once = state(relink_db)
    r = run(pg_env, "--commit")
    assert r.returncode == 0, r.stdout + r.stderr
    assert state(relink_db) == once


def test_rl24_report_counts_what_could_not_be_linked(relink_db, pg_env):
    r = run(pg_env, "--commit")
    assert "record_landuse" in r.stdout and "no match 1" in r.stdout      # record C
    assert "COMMITTED" in r.stdout


def test_rl25_without_a_backup_schema_there_is_nothing_to_do(pg, pg_env):
    conn = psycopg2.connect(**pg)
    conn.autocommit = True
    conn.cursor().execute(f"DROP SCHEMA IF EXISTS metadata CASCADE; DROP SCHEMA IF EXISTS {BK} CASCADE;")
    conn.close()
    r = run(pg_env, "--commit")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "nothing to relink" in r.stdout
