"""Throwaway PostgreSQL for the `db` tests. Never stage or dev.

Two ways to get one:
  * TEST_DATABASE_URL (CI service container): postgresql://user:pass@host:port/dbname, must be empty/disposable.
  * otherwise a private cluster is started with the local PostgreSQL binaries (initdb) in a temp folder and removed at the end.
Tests skip when neither is available.
"""
import glob
import os
import shutil
import socket
import subprocess
import tempfile
from urllib.parse import urlparse

import pytest

from tests.conftest import ROOT

SCHEMA_SQL = ROOT / "Migration" / "validate_schema.sql"


def _pg_bin():
    for d in sorted(glob.glob("/usr/lib/postgresql/*/bin"), reverse=True):
        if os.path.exists(f"{d}/initdb"):
            return d
    return None


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _load_schema(conn_kwargs):
    import psycopg2
    sql = "\n".join(l for l in SCHEMA_SQL.read_text(encoding="utf-8").splitlines()
                    if not l.startswith("\\"))                    # drop psql meta-commands (\restrict)
    conn = psycopg2.connect(**conn_kwargs)
    conn.autocommit = True
    with conn.cursor() as cur:
        cur.execute("DROP SCHEMA IF EXISTS validate CASCADE; DROP SCHEMA IF EXISTS harvest CASCADE;")
        cur.execute(sql)
        cur.execute(HARVEST_SQL)
    conn.close()


# harvest.* is not in validate_schema.sql; same columns as Harvesting/EUCAP/harvest_eucap_projects.py creates
HARVEST_SQL = """
CREATE SCHEMA harvest;
CREATE TABLE harvest.projects (code character varying(99) NOT NULL, title text, funding character varying(255),
    website text, grantnr character varying(99) NOT NULL, source character varying(99), keywords text[],
    description text, cordis_url text);
CREATE UNIQUE INDEX idx_hrv_prj_grant_code ON harvest.projects (code, grantnr);
CREATE TABLE harvest.items (identifier text, identifiertype text, uri text, resultobject text, resulttype text,
    doimetadata text, hash text, source text, insert_date timestamp without time zone DEFAULT CURRENT_TIMESTAMP,
    itemtype text, title text, language text, date text, project text, turtle text, error text,
    updated_date timestamp without time zone);
CREATE UNIQUE INDEX idx_hrv_items_hash ON harvest.items (hash);
"""


@pytest.fixture(scope="session")
def pg():
    """Connection kwargs of a disposable database with the validate schema loaded."""
    url = os.environ.get("TEST_DATABASE_URL")
    tmp = None
    proc_dir = None
    if url:
        u = urlparse(url)
        kw = dict(host=u.hostname, port=u.port or 5432, dbname=u.path.lstrip("/"), user=u.username, password=u.password or "")
    else:
        b = _pg_bin()
        if not b:
            pytest.skip("no PostgreSQL binaries and no TEST_DATABASE_URL")
        tmp = tempfile.mkdtemp(prefix="msp_test_pg_")
        proc_dir = os.path.join(tmp, "data")
        port = _free_port()
        subprocess.run([f"{b}/initdb", "-D", proc_dir, "-U", "test", "--auth=trust", "-E", "UTF8"],
                       check=True, capture_output=True)
        subprocess.run([f"{b}/pg_ctl", "-D", proc_dir, "-o", f"-p {port} -k {tmp} -c listen_addresses=127.0.0.1",
                        "-l", os.path.join(tmp, "pg.log"), "-w", "start"], check=True, capture_output=True)
        subprocess.run([f"{b}/createdb", "-h", "127.0.0.1", "-p", str(port), "-U", "test", "msp_test"], check=True)
        kw = dict(host="127.0.0.1", port=port, dbname="msp_test", user="test", password="")
    _load_schema(kw)
    yield kw
    if proc_dir:
        subprocess.run([f"{_pg_bin()}/pg_ctl", "-D", proc_dir, "-m", "immediate", "stop"], capture_output=True)
        shutil.rmtree(tmp, ignore_errors=True)


@pytest.fixture
def pg_env(pg, monkeypatch):
    """Environment that points the pipeline scripts at the throwaway database."""
    for k in list(os.environ):
        if k.startswith(("DB_", "POSTGRES_")):
            monkeypatch.delenv(k)
    monkeypatch.setenv("DB_HOST", pg["host"]); monkeypatch.setenv("DB_PORT", str(pg["port"]))
    monkeypatch.setenv("DB_NAME", pg["dbname"]); monkeypatch.setenv("DB_USER", pg["user"])
    monkeypatch.setenv("DB_PASSWORD", pg["password"] or "x"); monkeypatch.setenv("DB_SCHEMA", "validate")
    monkeypatch.delenv("MSP_READ_ONLY", raising=False)
    return dict(os.environ)


def snapshot(pg):
    """{table: row count} plus a sorted list of (table, column, type) and indexes: for before/after comparison."""
    import psycopg2
    conn = psycopg2.connect(**pg)
    cur = conn.cursor()
    cur.execute("SELECT table_schema, table_name FROM information_schema.tables "
                "WHERE table_schema IN ('validate','harvest') AND table_type='BASE TABLE' ORDER BY 1,2")
    counts = {}
    for s, t in cur.fetchall():
        cur.execute(f'SELECT count(*) FROM "{s}"."{t}"')
        counts[f"{s}.{t}"] = cur.fetchone()[0]
    cur.execute("SELECT table_schema, table_name, column_name, data_type FROM information_schema.columns "
                "WHERE table_schema IN ('validate','harvest') ORDER BY 1,2,3")
    cols = cur.fetchall()
    cur.execute("SELECT schemaname, indexname FROM pg_indexes WHERE schemaname IN ('validate','harvest') ORDER BY 1,2")
    idx = cur.fetchall()
    conn.close()
    return counts, cols, idx


SEED_SQL = ROOT / "tests" / "seed" / "seed.sql"


@pytest.fixture
def seeded(pg):
    """Empty the validate tables, then load tests/seed/seed.sql (synthetic rows only)."""
    import psycopg2
    conn = psycopg2.connect(**pg)
    conn.autocommit = True
    with conn.cursor() as cur:
        cur.execute("SELECT format('%I.%I', schemaname, tablename) FROM pg_tables "
                    "WHERE schemaname IN ('validate','harvest') AND tablename LIKE '%backup%'")   # left by earlier tests
        for (name,) in cur.fetchall():
            cur.execute(f"DROP TABLE {name}")
        cur.execute("SELECT string_agg(format('%I.%I', schemaname, tablename), ', ') FROM pg_tables "
                    "WHERE schemaname IN ('validate','harvest')")
        cur.execute(f"TRUNCATE {cur.fetchone()[0]} CASCADE")
        cur.execute(SEED_SQL.read_text(encoding="utf-8"))
    conn.close()
    return pg


_SKIP_DIRS = {"logs", "_archive", ".git", "__pycache__", "tests", ".github", ".claude"}


@pytest.fixture
def sandbox(tmp_path, pg):
    """A copy of the repo (code, inputs and existing outputs, but no logs, .env or file over 15 MB) so a pipeline run cannot overwrite the real files."""
    def ignore(d, names):
        return [n for n in names if n in _SKIP_DIRS or n == ".env"
                or (os.path.isfile(os.path.join(d, n)) and os.path.getsize(os.path.join(d, n)) > 15_000_000)]
    dst = tmp_path / "repo"
    shutil.copytree(ROOT, dst, ignore=ignore)
    (dst / "data").mkdir(exist_ok=True)
    fx = ROOT / "tests" / "fixtures" / "data"      # recorded/synthetic inputs of skipped steps 6 and 16
    for f in fx.glob("*.json"):
        shutil.copy(f, dst / "data" / f.name)
    # some SoilVoc scripts read DB_*1 straight from <repo>/.env: give the sandbox one that points at the throwaway database
    (dst / ".env").write_text("".join(f"DB_{k}1={pg[v] or 'x'}\n" for k, v in (("HOST", "host"), ("PORT", "port"), ("NAME", "dbname"),
                              ("USER", "user"), ("PASSWORD", "password"))) + "DB_SCHEMA1=validate\n")
    return dst


@pytest.fixture
def offline_env(pg_env):
    """Same as pg_env, plus a dead proxy: any call to an external API fails fast instead of reaching the internet."""
    env = dict(pg_env)
    for k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
        env[k] = "http://127.0.0.1:9"
    for k, name in (("HOST", "host"), ("PORT", "port"), ("NAME", "dbname"), ("USER", "user"), ("PASSWORD", "password")):
        env[f"DB_{k}1"] = env[f"DB_{k}"]          # SoilVoc scripts read DB_*1
    env["DB_SCHEMA1"] = "validate"
    env["NO_PROXY"] = "127.0.0.1,localhost"
    return env
