#!/usr/bin/env python3
"""
enrich_missing_abstracts.py
============================
Enriches harvest.items records that have empty/null abstracts by querying
external registries (Crossref → DataCite → OpenAlex, in priority order).

What this script does:
  1. Reads all harvest.items rows where abstract is empty/null AND
     identifiertype = 'doi' (JSON payloads only).
  2. Skips DOIs that the cache (data/enrich_abstracts_cache.json) says had no
     abstract in any registry when last checked (within --recheck-days).
  3. Looks each remaining DOI up once (records sharing a DOI share the answer):
       a. Crossref, 100 DOIs per request   (GET /works?filter=doi:a,doi:b,...)
       b. DataCite, one request per DOI, only for DOIs Crossref did not return
          (a DOI belongs to one registration agency)
       c. OpenAlex, 50 DOIs per request    (GET /works?filter=doi:a|b|...)
     The first registry with an abstract wins, as in the per-DOI chain.
     --no-batch uses the old per-DOI chain instead.
  4. Writes the abstract into resultobject (batched UPDATE) and caches every DOI
     that all registries answered without an abstract. Errors are never cached.

Usage:
    python enrich_missing_abstracts.py --dry-run            # look up, write nothing to the DB
    python enrich_missing_abstracts.py                      # enrich every missing-abstract DOI record
    python enrich_missing_abstracts.py --limit 100          # first N records only
    python enrich_missing_abstracts.py --source openaire    # one source
    python enrich_missing_abstracts.py --ignore-cache       # look up cached misses again
    python enrich_missing_abstracts.py --no-batch           # old per-DOI chain

Author: MissionSoil Data Pipeline
"""

# --- Clean_MissionSoil-Data bootstrap: repo root on sys.path, .env loaded by common.db ---
import sys as _sys, pathlib as _pl
_ROOT = next(p for p in _pl.Path(__file__).resolve().parents if (p / "common" / "db.py").is_file())
if str(_ROOT) not in _sys.path:
    _sys.path.insert(0, str(_ROOT))
from common.db import DATA_DIR, get_connection, db_config  # noqa: E402,F401  (loads .env)
# --------------------------------------------------------------------------------------------
import argparse
import datetime as dt
import json
import logging
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Set, Tuple

import requests
from psycopg2.extras import execute_values
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------
# DB settings come from the repo-root .env via common.db (the original hard-coded DB_NAME = "msp-kh-dev")

# The URLs can be pointed at a recorded local reply server for tests. The single-DOI
# templates keep the {doi} placeholder; the *_WORKS_API ones are the list endpoints.
CROSSREF_API = os.environ.get("CROSSREF_API", "https://api.crossref.org/works/{doi}")
DATACITE_API = os.environ.get("DATACITE_API", "https://api.datacite.org/dois/{doi}")
OPENALEX_API = os.environ.get("OPENALEX_API", "https://api.openalex.org/works/https://doi.org/{doi}")
CROSSREF_WORKS_API = os.environ.get("CROSSREF_WORKS_API", "https://api.crossref.org/works")
OPENALEX_WORKS_API = os.environ.get("OPENALEX_WORKS_API", "https://api.openalex.org/works")
DATACITE_WORKS_API = os.environ.get("DATACITE_WORKS_API", "https://api.datacite.org/dois")

CONTACT = "admin@soilwise.eu"
HEADERS_CROSSREF = {"User-Agent": f"MissionSoilHarvester/1.0 (mailto:{CONTACT})"}
HEADERS_OPENALEX = {"User-Agent": f"mailto:{CONTACT}"}

REQUEST_TIMEOUT = 10        # seconds per single-DOI call
BATCH_TIMEOUT = 60          # seconds per list call (up to 100 works)
CROSSREF_BATCH = 100
DATACITE_BATCH = 100
OPENALEX_BATCH = 50
# Crossref's polite pool allows 3 concurrent requests (x-concurrency-limit); OpenAlex 10 req/s.
CROSSREF_CONCURRENCY = 3
OPENALEX_CONCURRENCY = 3
# Requests per second, shared by all threads (published limits: Crossref polite pool 3/s for
# list queries and 10/s for single works, DataCite ~10/s per IP, OpenAlex 10/s).
# ENRICH_PACE=0 switches pacing off (tests against the local replay server).
_PACING = os.environ.get("ENRICH_PACE", "1") != "0"
RATE_CROSSREF_LIST, RATE_CROSSREF_SINGLE, RATE_DATACITE, RATE_OPENALEX = 3, 10, 8, 8
RETRY_BACKOFF = float(os.environ.get("ENRICH_RETRY_BACKOFF", "1"))
DEFAULT_CACHE = DATA_DIR / "enrich_abstracts_cache.json"
DEFAULT_RECHECK_DAYS = 30
WRITE_BATCH = 50

# A DOI that can go into a list filter: Crossref splits filters on ',', OpenAlex on '|',
# DataCite quotes each DOI in its query ("...").
BATCHABLE = re.compile(r'^10\.\d{4,9}/[^\s,|"\\]+$')

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("enrich_abstracts")

# Answer states of one lookup
FOUND, KNOWN, ABSENT, ERROR = "found", "known", "absent", "error"
#   FOUND : registry has the DOI and an abstract
#   KNOWN : registry has the DOI, no abstract
#   ABSENT: registry does not have the DOI (404 / not in the list reply)
#   ERROR : no usable answer (network error, 429/5xx after retries, bad JSON)


# ---------------------------------------------------------------------------
# HTTP: one session per thread, retries on 429/5xx (Retry-After respected)
# ---------------------------------------------------------------------------
_local = threading.local()
_crossref_slots = threading.BoundedSemaphore(CROSSREF_CONCURRENCY)
_openalex_slots = threading.BoundedSemaphore(OPENALEX_CONCURRENCY)


class Pace:
    """At most `per_sec` request starts per second across all threads."""

    def __init__(self, per_sec: float):
        self.interval = 1.0 / per_sec
        self.next = 0.0
        self.lock = threading.Lock()

    def wait(self):
        if not _PACING:
            return
        with self.lock:
            now = time.monotonic()
            start = max(now, self.next)
            self.next = start + self.interval
        if start > now:
            time.sleep(start - now)


_pace_crossref_list = Pace(RATE_CROSSREF_LIST)
_pace_crossref = Pace(RATE_CROSSREF_SINGLE)
_pace_datacite = Pace(RATE_DATACITE)
_pace_openalex = Pace(RATE_OPENALEX)


def _session() -> requests.Session:
    s = getattr(_local, "session", None)
    if s is None:
        retry = Retry(total=4, connect=1, read=2, status=4, backoff_factor=RETRY_BACKOFF,
                      status_forcelist=(429, 500, 502, 503, 504), allowed_methods=frozenset({"GET"}),
                      respect_retry_after_header=True, raise_on_status=False)
        s = requests.Session()
        adapter = HTTPAdapter(max_retries=retry, pool_connections=4, pool_maxsize=16)
        s.mount("http://", adapter)
        s.mount("https://", adapter)
        _local.session = s
    return s


def _get(url, slots=None, pace=None, **kw):
    """GET through the thread's session. Returns the response, or None on a network error."""
    try:
        if slots is None:
            if pace:
                pace.wait()
            return _session().get(url, **kw)
        with slots:
            if pace:
                pace.wait()
            return _session().get(url, **kw)
    except requests.exceptions.RequestException as e:
        logger.debug(f"GET {url} failed: {e}")
        return None


def doi_key(doi: str) -> str:
    return (doi or "").strip().lower()


def chunks(items: List[str], size: int) -> Iterable[List[str]]:
    for i in range(0, len(items), size):
        yield items[i:i + size]


# ---------------------------------------------------------------------------
# Abstract recovery helpers
# ---------------------------------------------------------------------------
def _strip_jats_xml(text: str) -> str:
    """Remove JATS XML tags from Crossref abstracts (e.g., <jats:p>)."""
    return re.sub(r"<[^>]+>", " ", text).strip()


def _datacite_abstract(attributes: dict) -> Optional[str]:
    descriptions = attributes.get("descriptions", []) or []
    # Prefer 'Abstract' type; fall back to first description
    for desc in descriptions:
        if (desc.get("descriptionType") or "").lower() == "abstract" and desc.get("description"):
            return desc["description"].strip()
    if descriptions and descriptions[0].get("description"):
        return descriptions[0]["description"].strip()
    return None


def _reconstruct_from_inverted_index(inverted: dict) -> str:
    """Reconstruct plaintext abstract from OpenAlex abstract_inverted_index."""
    position_word = []
    for word, positions in inverted.items():
        for pos in positions:
            position_word.append((pos, word))
    position_word.sort()
    return " ".join(w for _, w in position_word)


def _single(url, parse, slots=None, headers=None, pace=None) -> Tuple[str, Optional[str]]:
    r = _get(url, slots=slots, pace=pace, headers=headers, timeout=REQUEST_TIMEOUT)
    if r is None:
        return ERROR, None
    if r.status_code == 404:
        return ABSENT, None
    if r.status_code != 200:
        logger.debug(f"HTTP {r.status_code} for {url}")
        return ERROR, None
    try:
        abstract = parse(r.json())
    except ValueError:
        return ERROR, None
    return (FOUND, abstract) if abstract else (KNOWN, None)


def lookup_crossref(doi: str) -> Tuple[str, Optional[str]]:
    def parse(body):
        a = (body.get("message") or {}).get("abstract")
        return _strip_jats_xml(a) if a else None
    return _single(CROSSREF_API.format(doi=doi), parse, _crossref_slots, HEADERS_CROSSREF, _pace_crossref)


def lookup_datacite(doi: str) -> Tuple[str, Optional[str]]:
    return _single(DATACITE_API.format(doi=doi),
                   lambda body: _datacite_abstract((body.get("data") or {}).get("attributes") or {}),
                   pace=_pace_datacite)


def lookup_openalex(doi: str) -> Tuple[str, Optional[str]]:
    def parse(body):
        inv = body.get("abstract_inverted_index")
        return _reconstruct_from_inverted_index(inv) if inv else None
    return _single(OPENALEX_API.format(doi=doi), parse, _openalex_slots, HEADERS_OPENALEX, _pace_openalex)


# Kept for callers of the old API: abstract text or None.
def try_crossref(doi: str) -> Optional[str]:
    return lookup_crossref(doi)[1]


def try_datacite(doi: str) -> Optional[str]:
    return lookup_datacite(doi)[1]


def try_openalex(doi: str) -> Optional[str]:
    return lookup_openalex(doi)[1]


def recover_abstract(doi: str) -> Tuple[Optional[str], Optional[str], bool]:
    """Per-DOI chain Crossref -> DataCite -> OpenAlex.
    Returns (abstract, registry, had_error). had_error=True means the miss must not be cached."""
    had_error = False
    for name, fn in (("crossref", lookup_crossref), ("datacite", lookup_datacite), ("openalex", lookup_openalex)):
        state, abstract = fn(doi)
        if state == FOUND:
            return abstract, name, had_error
        had_error |= state == ERROR
    return None, None, had_error


# ---------------------------------------------------------------------------
# Batch lookups. Each returns ({doi_key: state/abstract}, ok). ok=False: the request failed.
# ---------------------------------------------------------------------------
def parse_crossref_batch(body: dict) -> Dict[str, Optional[str]]:
    """{doi_key: abstract or None} for every work in a Crossref list reply."""
    out = {}
    for w in (body.get("message") or {}).get("items") or []:
        a = w.get("abstract")
        out[doi_key(w.get("DOI"))] = _strip_jats_xml(a) if a else None
    return out


def parse_datacite_batch(body: dict) -> Dict[str, Optional[str]]:
    return {doi_key(w.get("id") or (w.get("attributes") or {}).get("doi")): _datacite_abstract(w.get("attributes") or {})
            for w in body.get("data") or []}


def parse_openalex_batch(body: dict) -> Dict[str, Optional[str]]:
    out = {}
    for w in body.get("results") or []:
        key = doi_key(re.sub(r"^https?://(dx\.)?doi\.org/", "", w.get("doi") or "", flags=re.I))
        inv = w.get("abstract_inverted_index")
        out[key] = _reconstruct_from_inverted_index(inv) if inv else None
    return out


def batch_states(chunk: List[str], answered: Dict[str, Optional[str]]) -> Dict[str, Tuple[str, Optional[str]]]:
    """Turn a list reply into the per-DOI states of the single-DOI lookups."""
    res = {}
    for d in chunk:
        k = doi_key(d)
        if k not in answered:
            res[k] = (ABSENT, None)
        elif answered[k]:
            res[k] = (FOUND, answered[k])
        else:
            res[k] = (KNOWN, None)
    return res


def crossref_batch(chunk: List[str]):
    r = _get(CROSSREF_WORKS_API, slots=_crossref_slots, pace=_pace_crossref_list, headers=HEADERS_CROSSREF, timeout=BATCH_TIMEOUT,
             params={"filter": ",".join("doi:" + d for d in chunk), "select": "DOI,abstract",
                     "rows": len(chunk), "mailto": CONTACT})
    return _batch_reply(r, chunk, parse_crossref_batch)


def datacite_batch(chunk: List[str]):
    r = _get(DATACITE_WORKS_API, pace=_pace_datacite, timeout=BATCH_TIMEOUT,
             params={"query": " OR ".join(f'doi:"{d}"' for d in chunk), "page[size]": len(chunk),
                     "fields[dois]": "doi,descriptions"})
    return _batch_reply(r, chunk, parse_datacite_batch)


def openalex_batch(chunk: List[str]):
    r = _get(OPENALEX_WORKS_API, slots=_openalex_slots, pace=_pace_openalex, headers=HEADERS_OPENALEX, timeout=BATCH_TIMEOUT,
             params={"filter": "doi:" + "|".join(chunk), "select": "doi,abstract_inverted_index",
                     "per-page": len(chunk), "mailto": CONTACT})
    return _batch_reply(r, chunk, parse_openalex_batch)


def _batch_reply(r, chunk, parse):
    """(states, how): how = 'ok', 'network' (no answer: do not retry one by one) or 'http' (fall back)."""
    if r is None:
        return {}, "network"
    if r.status_code != 200:
        logger.warning(f"list request answered HTTP {r.status_code} for {len(chunk)} DOIs; looking them up one by one")
        return {}, "http"
    try:
        return batch_states(chunk, parse(r.json())), "ok"
    except ValueError:
        return {}, "http"


# ---------------------------------------------------------------------------
# Cache of DOIs with no abstract in any registry
# ---------------------------------------------------------------------------
def load_cache(path: Path) -> dict:
    if path and path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (ValueError, OSError) as e:
            logger.warning(f"Cache {path} unreadable ({e}); starting with an empty cache.")
    return {}


def save_cache(path: Path, cache: dict):
    if not path:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(cache, indent=0, sort_keys=True), encoding="utf-8")
    tmp.replace(path)


def is_cached_miss(cache: dict, key: str, today: dt.date, recheck_days: int) -> bool:
    e = cache.get(key)
    if not e or e.get("result") != "none":
        return False
    try:
        checked = dt.date.fromisoformat(e.get("checked", ""))
    except ValueError:
        return False
    return (today - checked).days < recheck_days


# ---------------------------------------------------------------------------
# Database helpers
# ---------------------------------------------------------------------------
def get_db_connection():
    return get_connection()


def fetch_records_missing_abstracts(conn, source: Optional[str] = None, limit: Optional[int] = None):
    """Return list of (hash, identifier, source, resultobject_json) for DOI records with no abstract."""
    filters = [
        "identifiertype = 'doi'",
        # Only JSON payloads: YAML items (CORDIS / EU CAP, identifiertype 'doi') would make the
        # ::jsonb cast fail. CASE guarantees the cast is never evaluated for non-JSON rows.
        "resulttype IN ('schema.org', 'json')",
        "coalesce(trim(CASE WHEN resulttype IN ('schema.org', 'json') "
        "THEN resultobject::jsonb->>'abstract' END), '') = ''",
    ]
    params = []
    if source:
        filters.append("source = %s")
        params.append(source)
    sql = f"""
        SELECT hash, identifier, source, resultobject
        FROM harvest.items
        WHERE {' AND '.join(filters)}
        ORDER BY identifier
        {'LIMIT %s' if limit else ''};
    """
    if limit:
        params.append(limit)
    cur = conn.cursor()
    cur.execute(sql, params)
    rows = cur.fetchall()
    cur.close()
    logger.info(f"Found {len(rows):,} DOI records with missing abstracts.")
    return rows


def patch_resultobject(resultobject_raw, abstract: str) -> str:
    try:
        obj = json.loads(resultobject_raw) if resultobject_raw else {}
    except json.JSONDecodeError:
        obj = {}
    obj["abstract"] = abstract
    return json.dumps(obj, ensure_ascii=False)


UPDATE_SQL = """
    UPDATE harvest.items
    SET resultobject = data.resultobject::text,
        insert_date  = NOW()
    FROM (VALUES %s) AS data(rec_hash, resultobject)
    WHERE harvest.items.hash = data.rec_hash;
"""


# ---------------------------------------------------------------------------
# Lookup driver
# ---------------------------------------------------------------------------
class Progress:
    def __init__(self, label, total):
        self.label, self.total, self.done, self.t0 = label, total, 0, time.time()

    def add(self, n, found):
        before = self.done
        self.done += n
        if self.done // 100 > before // 100 or self.done >= self.total:
            el = time.time() - self.t0
            logger.info(f"[{self.label}] Progress: {self.done:,}/{self.total:,} "
                        f"({self.done / max(self.total, 1) * 100:.1f}%) | Recovered: {found:,} | "
                        f"Speed: {self.done / el if el > 0 else 0:.1f} DOI/sec")


def lookup_all(dois: List[str], workers: int, batch: bool, on_found, on_phase_end=None):
    """Find abstracts for unique DOIs. Calls on_found(key, abstract, registry) as they come in.
    Returns the set of keys with an error in some phase (their misses are not cached)."""
    errors: Set[str] = set()
    found: Set[str] = set()
    by_key = {doi_key(d): d for d in dois}

    def record(k, state, abstract, registry):
        if state == FOUND and k not in found:
            found.add(k)
            on_found(k, abstract, registry)
        elif state == ERROR:
            errors.add(k)

    def single_phase(label, fn, dois, registry, on_state=None):
        """One request per DOI, with a progress line every 100 DOIs."""
        if not dois:
            return
        prog = Progress(label, len(dois))
        futs = {ex.submit(fn, d): doi_key(d) for d in dois}
        for f in as_completed(futs):
            state, abstract = f.result()
            if on_state:
                on_state(futs[f], state)
            record(futs[f], state, abstract, registry)
            prog.add(1, len(found))

    with ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
        if not batch:
            prog = Progress("per-DOI", len(by_key))
            futs = {ex.submit(recover_abstract, d): k for k, d in by_key.items()}
            for f in as_completed(futs):
                k = futs[f]
                abstract, registry, had_error = f.result()
                if abstract:
                    record(k, FOUND, abstract, registry)
                elif had_error:
                    errors.add(k)
                prog.add(1, len(found))
            return errors

        plain = [d for d in by_key.values() if BATCHABLE.match(d)]
        odd = [d for d in by_key.values() if not BATCHABLE.match(d)]

        # 1. Crossref, in lists of 100
        crossref_known: Set[str] = set()
        crossref_absent: Set[str] = set()      # not in the list reply (alias DOIs land here)
        prog = Progress("crossref", len(plain))
        fallback: List[str] = []
        futs = {ex.submit(crossref_batch, c): c for c in chunks(plain, CROSSREF_BATCH)}
        for f in as_completed(futs):
            chunk = futs[f]
            states, how = f.result()
            if how == "http":
                fallback += chunk
            elif how == "network":
                errors.update(doi_key(d) for d in chunk)
            for k, (state, abstract) in states.items():
                if state in (FOUND, KNOWN):
                    crossref_known.add(k)
                elif state == ABSENT:
                    crossref_absent.add(k)
                record(k, state, abstract, "crossref")
            prog.add(len(chunk), len(found))
        single_phase("crossref one-by-one", lookup_crossref, fallback, "crossref",
                     lambda k, st: crossref_known.add(k) if st in (FOUND, KNOWN) else None)
        if on_phase_end:
            on_phase_end()

        # 2. DataCite, in lists of 100, only for DOIs Crossref does not hold
        #    (a DOI has one registration agency). Checked 2026-12-10: a DOI missing from the
        #    list reply is also a 404 one by one, so no single-lookup fallback is needed here.
        todo = [d for d in plain if doi_key(d) not in found and doi_key(d) not in crossref_known]
        datacite_known: Set[str] = set()
        prog = Progress("datacite", len(todo))
        fallback = []
        futs = {ex.submit(datacite_batch, c): c for c in chunks(todo, DATACITE_BATCH)}
        for f in as_completed(futs):
            chunk = futs[f]
            states, how = f.result()
            if how == "http":
                fallback += chunk
            elif how == "network":
                errors.update(doi_key(d) for d in chunk)
            for k, (state, abstract) in states.items():
                if state in (FOUND, KNOWN):
                    datacite_known.add(k)
                record(k, state, abstract, "datacite")
            prog.add(len(chunk), len(found))
        single_phase("datacite one-by-one", lookup_datacite, fallback, "datacite",
                     lambda k, st: datacite_known.add(k) if st in (FOUND, KNOWN) else None)

        # 2b. Not in the Crossref list reply and not a DataCite DOI: ask Crossref for the single
        #     work, which follows alias DOIs the list filter does not match (still before OpenAlex).
        todo = [d for d in plain if doi_key(d) in crossref_absent
                and doi_key(d) not in found and doi_key(d) not in datacite_known]
        single_phase("crossref aliases", lookup_crossref, todo, "crossref")
        if on_phase_end:
            on_phase_end()

        # 3. OpenAlex, in lists of 50
        todo = [d for d in plain if doi_key(d) not in found]
        prog = Progress("openalex", len(todo))
        fallback = []
        futs = {ex.submit(openalex_batch, c): c for c in chunks(todo, OPENALEX_BATCH)}
        for f in as_completed(futs):
            chunk = futs[f]
            states, how = f.result()
            if how == "http":
                fallback += chunk
            elif how == "network":
                errors.update(doi_key(d) for d in chunk)
            for k, (state, abstract) in states.items():
                record(k, state, abstract, "openalex")
            # not in the list reply: the single lookup follows merged works (another canonical DOI)
            fallback += [d for d in chunk if states.get(doi_key(d), (None,))[0] == ABSENT]
            prog.add(len(chunk), len(found))
        single_phase("openalex merged works", lookup_openalex, fallback, "openalex")

        # 4. DOIs that cannot go into a list filter: the per-DOI chain
        prog = Progress("odd DOIs, per-DOI chain", len(odd))
        for d, (abstract, registry, had_error) in zip(odd, ex.map(recover_abstract, odd)):
            k = doi_key(d)
            if abstract:
                record(k, FOUND, abstract, registry)
            elif had_error:
                errors.add(k)
            prog.add(1, len(found))
        if on_phase_end:
            on_phase_end()
    return errors


def run_enrichment(
    dry_run: bool = False,
    source: Optional[str] = None,
    limit: Optional[int] = None,
    workers: int = 12,
    batch: bool = True,
    cache_path: Optional[Path] = DEFAULT_CACHE,
    recheck_days: int = DEFAULT_RECHECK_DAYS,
    ignore_cache: bool = False,
):
    conn = get_db_connection()
    records = fetch_records_missing_abstracts(conn, source=source, limit=limit)

    if not records:
        logger.info("No records to enrich. Exiting.")
        conn.close()
        return

    today = dt.date.today()
    cache = load_cache(cache_path) if cache_path else {}
    by_key: Dict[str, list] = {}
    for rec in records:
        by_key.setdefault(doi_key(rec[1]), []).append(rec)
    skipped_keys = set() if ignore_cache else {k for k in by_key if is_cached_miss(cache, k, today, recheck_days)}
    todo = [by_key[k][0][1].strip() for k in by_key if k not in skipped_keys]
    skipped_records = sum(len(by_key[k]) for k in skipped_keys)

    stats = {"total": len(records), "recovered": 0, "not_found": 0, "errors": 0,
             "crossref": 0, "datacite": 0, "openalex": 0}
    start_time = time.time()
    logger.info(
        f"Starting enrichment of {len(records):,} records / {len(by_key):,} unique DOIs "
        f"(workers={workers}, batch={batch}, dry_run={dry_run}); "
        f"{len(skipped_keys):,} DOIs ({skipped_records:,} records) skipped as cached misses, "
        f"{len(todo):,} DOIs to look up"
    )

    updates_batch: List[Tuple[str, str]] = []
    lock = threading.Lock()

    def flush_batch():
        if dry_run or not updates_batch:
            updates_batch.clear()
            return
        cur = conn.cursor()
        execute_values(cur, UPDATE_SQL, updates_batch, template="(%s, %s)")
        conn.commit()
        cur.close()
        updates_batch.clear()

    found_keys: Set[str] = set()

    def on_found(key, abstract, registry):
        with lock:
            found_keys.add(key)
            for rec_hash, doi, _src, resultobject_raw in by_key[key]:
                stats["recovered"] += 1
                stats[registry] += 1
                updates_batch.append((rec_hash, patch_resultobject(resultobject_raw, abstract)))
                if dry_run:
                    logger.info(f"[DRY RUN] Would update hash={rec_hash[:12]}... (DOI={doi}) from {registry}")
            if len(updates_batch) >= WRITE_BATCH:
                flush_batch()

    def on_phase_end():
        with lock:
            flush_batch()

    errors = lookup_all(todo, workers, batch, on_found, on_phase_end)
    with lock:
        flush_batch()
    conn.close()

    # Cache the definite misses (every registry answered, none had an abstract)
    new_misses = 0
    for k in (doi_key(d) for d in todo):
        if k in found_keys:
            cache.pop(k, None)
        elif k in errors:
            stats["errors"] += len(by_key[k])
        else:
            cache[k] = {"result": "none", "checked": today.isoformat()}
            new_misses += 1
    stats["not_found"] = stats["total"] - stats["recovered"] - stats["errors"] - skipped_records
    if cache_path:
        save_cache(cache_path, cache)

    elapsed = time.time() - start_time
    logger.info("=" * 60)
    logger.info("ENRICHMENT COMPLETE")
    logger.info(f"  Total DOI records processed : {stats['total']:,}")
    logger.info(f"  Abstracts recovered         : {stats['recovered']:,}  "
                f"({stats['recovered']/stats['total']*100:.1f}%)")
    logger.info(f"  Not found in any registry   : {stats['not_found']:,}")
    logger.info(f"  Skipped (cached miss)       : {skipped_records:,}")
    logger.info(f"  Lookup errors (not cached)  : {stats['errors']:,}")
    logger.info(f"  from Crossref               : {stats['crossref']:,}")
    logger.info(f"  from DataCite               : {stats['datacite']:,}")
    logger.info(f"  from OpenAlex               : {stats['openalex']:,}")
    logger.info(f"  Cache                       : {new_misses:,} DOIs added -> {cache_path}")
    logger.info(f"  Total time                  : {elapsed:.1f}s")
    if dry_run:
        logger.info("  [DRY RUN] -- No database writes were made.")
    logger.info("=" * 60)
    return stats


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Enrich harvest.items records with missing abstracts via Crossref/DataCite/OpenAlex"
    )
    parser.add_argument("--dry-run", action="store_true",
                        help="Look up abstracts but do NOT write to the database (the miss cache is still updated).")
    parser.add_argument("--source", type=str, default=None,
                        help="Only enrich records from a specific source (e.g. openaire, ejpsoil).")
    parser.add_argument("--limit", type=int, default=None,
                        help="Maximum number of records to process (default: all).")
    parser.add_argument("--workers", type=int, default=12,
                        help="Parallel request threads (default: 12). Crossref and OpenAlex are capped at 3 "
                             "concurrent requests each.")
    parser.add_argument("--no-batch", action="store_true",
                        help="Old behaviour: one Crossref -> DataCite -> OpenAlex chain per DOI.")
    parser.add_argument("--cache", type=str, default=str(DEFAULT_CACHE),
                        help=f"Cache of DOIs with no abstract (default: {DEFAULT_CACHE}).")
    parser.add_argument("--recheck-days", type=int, default=DEFAULT_RECHECK_DAYS,
                        help=f"Look up a cached miss again after this many days (default: {DEFAULT_RECHECK_DAYS}).")
    parser.add_argument("--ignore-cache", action="store_true",
                        help="Look up every DOI, including cached misses (the cache is still updated).")
    args = parser.parse_args()

    run_enrichment(
        dry_run=args.dry_run,
        source=args.source,
        limit=args.limit,
        workers=args.workers,
        batch=not args.no_batch,
        cache_path=Path(args.cache) if args.cache else None,
        recheck_days=args.recheck_days,
        ignore_cache=args.ignore_cache,
    )
