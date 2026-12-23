#!/usr/bin/env python3
"""
complete_doi_metadata.py  (pipeline step 9, stage "augment")
--------------------------------------------------------------------------------
DOI completer. Ported from SoilWise harvesters-main/doi-completer/doi-completer.py; since
2026-12-18 it also completes two kinds of items without a DOI (see "Items without a DOI" below).

Many harvested items have a DOI but little else: the OpenAIRE items the SoilWise Solr
API delivers (step 7) carry no date and sometimes no author. On dev (2026-12-18) 28,782 of
28,822 DOI items to complete had no date. This step asks the DOI's registry and writes the
answer into the item, so the harmonizer (step 11) fills validate.records.publication_date and
record_person.

For every schema.org item in harvest.items with a DOI that lacks `datePublished` (and the
`date` column) or `author`/`creator`. Project items (additionalType "project", the
CORDIS projects) are left out: their DOI is a Crossref grant record whose date is the project start
and whose publisher is the Publications Office, not a publication.
  1. The DOI is the item's identifier; else the one DOI in its `url`, `sameAs` or
     distribution links (doi.org/...), only when there is exactly one. The identifier
     itself is never changed (the old harmonizer replaced it, which would split records).
  2. Lookup, batched, each source only for DOIs still missing a field:
       Crossref  100 DOIs per request   (registry of record for most articles)
       DataCite  100 DOIs per request   (Zenodo, PANGAEA, BonaRes ... datasets)
       OpenAIRE   10 DOIs per request   (the original completer's source; last, because
                                         it merges versions: its date may be another version's)
     The first source with a value wins, per field.
  3. Only missing keys are added to resultobject: datePublished (YYYY[-MM[-DD]]) and
     author [{"@type": "Person", "name": "Family, Given"}] (persons only, no organisations,
     at most 100). Nothing is overwritten. The registry's publisher (Zenodo, Elsevier BV, ...)
     is NOT added: the harmonizer would turn it into a record_organization link, and those
     links are research organisations (ZALF, EEA, ...), not repositories or publishing houses.
     harvest.items.doimetadata gets a small JSON: the DOI, the source of each field, the
     publisher if a registry gave one, the date.
  4. Every DOI answered (with or without fields) goes to data/doi_completer_cache.json and is
     not asked again for --recheck-days (default 30); the cached answer is still applied.
     Network errors are never cached. DOIs are looked up 2,000 at a time and the cache is saved
     after each block, so a stopped run keeps what it asked.

Items without a DOI (added 2026-12-18; on dev 4,048 data.europa.eu and 1,303 OpenAIRE records had no
date, and SoilWise Solr has none for them, only date_harvest):
  * OpenAIRE id as identifier ("50|od______2101::<32 hex>"): the OpenAIRE Graph by id, 10 ids per
    request (its limit), date and authors. Same pace as the DOI lookups (one server).
  * data.europa.eu dataset URI as identifier ("http://data.europa.eu/88u/dataset/<id>"): the portal's
    hub API, one dataset per request (its SPARQL endpoint refuses scripts), the dataset's `issued`
    date only (the portal has no persons). A 404 (dataset withdrawn) is an answer and is cached.
  Cache keys "openaire:<id>" / "dataeuropa:<id>"; doimetadata gets "id", "id_scheme", "id_from"
  instead of "doi", "doi_from". --no-openaire / --no-dataeuropa leave them out.
A `date` column counts as a date only when it starts with a year, as in the harmonizer's
parse_date (EU-FarmBook stored "Oct 31" before 2026-12-18).

Dry run by default: lookups run and the cache is saved (it holds public registry answers, like
step 8's cache), the database is only read. --commit also writes harvest.items, committing every
500 items; after a dry run it needs no new lookups.

    python Augmentation/Enrichment/complete_doi_metadata.py                 # dry run
    python Augmentation/Enrichment/complete_doi_metadata.py --commit        # write
    python Augmentation/Enrichment/complete_doi_metadata.py --limit 200 --source bonares
    python Augmentation/Enrichment/complete_doi_metadata.py --commit --no-openaire

API URLs can be pointed at a local server for tests: CROSSREF_WORKS_API, DATACITE_WORKS_API,
OPENAIRE_API, DATAEUROPA_DATASETS_API; DOI_COMPLETER_PACE=0 switches request pacing off.
--------------------------------------------------------------------------------
"""
# --- Clean_MissionSoil-Data bootstrap: repo root on sys.path, .env loaded by common.db ---
import sys as _sys, pathlib as _pl
_ROOT = next(p for p in _pl.Path(__file__).resolve().parents if (p / "common" / "db.py").is_file())
if str(_ROOT) not in _sys.path:
    _sys.path.insert(0, str(_ROOT))
from common.db import DATA_DIR, get_connection  # noqa: E402  (loads .env)
# --------------------------------------------------------------------------------------------
import argparse
import datetime as dt
import json
import os
import re
import time
from collections import Counter
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from urllib.parse import quote

import requests
from psycopg2.extras import execute_values
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

CROSSREF_WORKS_API = os.environ.get("CROSSREF_WORKS_API", "https://api.crossref.org/works")
DATACITE_WORKS_API = os.environ.get("DATACITE_WORKS_API", "https://api.datacite.org/dois")
OPENAIRE_API = os.environ.get("OPENAIRE_API", "https://api.openaire.eu/graph/v2/researchProducts")
DATAEUROPA_DATASETS_API = os.environ.get("DATAEUROPA_DATASETS_API", "https://data.europa.eu/api/hub/search/datasets")
CONTACT = "admin@soilwise.eu"                      # same polite-pool contact as step 8
HEADERS = {"User-Agent": f"MissionSoilHarvester/1.0 (mailto:{CONTACT})"}
BATCH = {"crossref": 100, "datacite": 100, "openaire": 10,    # OpenAIRE refuses more than 10 pids or ids
         "openaire_id": 10, "dataeuropa": 1}
PER_SEC = {"crossref": 3, "datacite": 8, "openaire": 1.5,   # OpenAIRE allows ~7,200 requests/hour
           "dataeuropa": 4}                                 # openaire_id shares the OpenAIRE pace (same server)
_PACING = os.environ.get("DOI_COMPLETER_PACE", "1") != "0"
TIMEOUT = 60
MAX_AUTHORS = 100
DEFAULT_CACHE = DATA_DIR / "doi_completer_cache.json"
FIELDS = ("datePublished", "author")          # written into resultobject when missing
CHUNK = 2000                                   # DOIs looked up (all sources) before the cache is saved

DOI_RE = re.compile(r"^10\.\d{4,9}/\S+$")
DOI_PREFIX = re.compile(r"^(https?://)?(dx\.)?doi\.org/", re.I)
DOI_LINK = re.compile(r"doi\.org/(10\.\d{4,9}/[^\s\"'<>?#]+)", re.I)
BATCHABLE = re.compile(r'^10\.\d{4,9}/[^\s,|"\\]+$')   # can go into a list filter / query
OPENAIRE_ID = re.compile(r"^\d\d\|([^|\s:]+::[0-9a-f]{32})$")           # 50|od______2101::ff97...
DATAEUROPA_URI = re.compile(r"^https?://data\.europa\.eu/88u/dataset/([^/?#\s]+)$")
# what each kind of item is looked up in, in this order, and which fields those sources can give
SOURCES = {"doi": ("crossref", "datacite", "openaire"), "openaire": ("openaire_id",), "dataeuropa": ("dataeuropa",)}
KIND_FIELDS = {"doi": FIELDS, "openaire": FIELDS, "dataeuropa": ("datePublished",)}
KIND_LABEL = {"openaire": "an OpenAIRE id", "dataeuropa": "a data.europa.eu dataset URI"}
ID_SCHEME = {"openaire": "openaire", "dataeuropa": "data.europa.eu"}
YEAR_FIRST = re.compile(r"^\s*\d{4}")


# ---------------------------------------------------------------------------------- DOIs
def doi_key(value: str) -> str:
    return DOI_PREFIX.sub("", (value or "").strip()).rstrip(".,;").lower()


def item_doi(identifier: str, obj: dict) -> Tuple[Optional[str], str]:
    """(doi, how): how = 'identifier' or 'link' (the one DOI among url / sameAs / distribution links)."""
    k = doi_key(identifier or "")
    if DOI_RE.match(k):
        return k, "identifier"
    links = []
    for key in ("url", "sameAs"):
        links += [v for v in _as_list(obj.get(key)) if isinstance(v, str)]
    for d in _as_list(obj.get("distribution")):
        if isinstance(d, dict):
            links += [d.get("url") or "", d.get("contentUrl") or ""]
        elif isinstance(d, str):
            links.append(d)
    found = {doi_key(m.group(1)) for v in links for m in DOI_LINK.finditer(v)}
    return (found.pop(), "link") if len(found) == 1 else (None, "")


def item_key(identifier: str, obj: dict) -> Tuple[Optional[str], str, str]:
    """(cache key, kind, how). A DOI first (identifier or the one doi.org link), then an OpenAIRE id or a
    data.europa.eu dataset URI as the identifier. (None, "", "") when the item has none of them."""
    doi, how = item_doi(identifier, obj)
    if doi:
        return doi, "doi", how
    ident = (identifier or "").strip()
    m = OPENAIRE_ID.match(ident)
    if m:
        return "openaire:" + m.group(1), "openaire", "identifier"
    m = DATAEUROPA_URI.match(ident)
    if m:
        return "dataeuropa:" + m.group(1), "dataeuropa", "identifier"
    return None, "", ""


def _as_list(v):
    return v if isinstance(v, list) else ([] if v in (None, "") else [v])


def is_project(obj: dict) -> bool:
    """CORDIS project items: their DOI is a Crossref grant record (start date, Publications Office), not a publication."""
    kinds = _as_list(obj.get("additionalType")) + _as_list(obj.get("@type"))
    return any(str(k).strip().lower() in ("project", "researchproject") for k in kinds)


def missing_fields(obj: dict, date_col: Optional[str]) -> List[str]:
    out = []
    if not obj.get("datePublished") and not YEAR_FIRST.match(date_col or ""):   # "Oct 31" is no date
        out.append("datePublished")
    if not (_as_list(obj.get("author")) or _as_list(obj.get("creator"))):
        out.append("author")
    return out


# ---------------------------------------------------------------------------------- parsing
def _date_parts(parts) -> Optional[str]:
    try:
        p = [int(x) for x in (parts or [[None]])[0] if x is not None]
    except (TypeError, ValueError, IndexError):
        return None
    if not p or not 1000 <= p[0] <= 2100:
        return None
    return "-".join([f"{p[0]:04d}"] + [f"{x:02d}" for x in p[1:3]])


def _authors(names) -> List[str]:
    """Drop empty names and repeats (case-insensitive), keep order, at most MAX_AUTHORS."""
    out, seen = [], set()
    for n in names:
        if n and n.lower() not in seen:
            seen.add(n.lower())
            out.append(n)
    return out[:MAX_AUTHORS]


def _person(family, given, name=None) -> Optional[str]:
    family, given = (family or "").strip(), (given or "").strip()
    if family and given:
        return f"{family}, {given}"
    return family or (name or "").strip() or None


def crossref_fields(w: dict) -> dict:
    out = {}
    for k in ("issued", "published", "published-print", "published-online"):
        d = _date_parts((w.get(k) or {}).get("date-parts"))
        if d:
            out["datePublished"] = d
            break
    names = _authors(_person(a.get("family"), a.get("given")) for a in w.get("author") or []
                     if isinstance(a, dict) and a.get("family"))   # {"name": ...} = a consortium, not a person
    if names:
        out["author"] = names
    if (w.get("publisher") or "").strip():
        out["publisher"] = w["publisher"].strip()
    return out


def datacite_fields(a: dict) -> dict:
    out = {}
    issued = [d.get("date") for d in a.get("dates") or [] if isinstance(d, dict) and d.get("dateType") == "Issued"]
    iso = next((d for d in issued if d and re.match(r"^\d{4}(-\d{2}){0,2}", d)), None)
    if iso:
        out["datePublished"] = re.match(r"^\d{4}(-\d{2}){0,2}", iso).group(0)
    elif str(a.get("publicationYear") or "").isdigit():
        out["datePublished"] = str(a["publicationYear"])
    names = []
    for c in a.get("creators") or []:
        if not isinstance(c, dict) or c.get("nameType") == "Organizational":
            continue
        if c.get("nameType") == "Personal" or c.get("familyName"):
            names.append(_person(c.get("familyName"), c.get("givenName"), c.get("name")))
    if _authors(names):
        out["author"] = _authors(names)
    pub = a.get("publisher")
    pub = pub.get("name") if isinstance(pub, dict) else pub
    if (pub or "").strip():
        out["publisher"] = pub.strip()
    return out


def openaire_fields(r: dict) -> dict:
    out = {}
    m = re.match(r"^\d{4}(-\d{2}){0,2}", r.get("publicationDate") or "")
    if m:
        out["datePublished"] = m.group(0)
    # an author with neither surname nor given name is an organisation ("European Environment Agency")
    names = _authors(_person(a.get("surname"), a.get("name"), a.get("fullName")) for a in r.get("authors") or []
                     if isinstance(a, dict) and (a.get("surname") or a.get("name")))
    if names:
        out["author"] = names
    if (r.get("publisher") or "").strip():
        out["publisher"] = r["publisher"].strip()
    return out


def dataeuropa_fields(res: dict) -> dict:
    """A data.europa.eu hub dataset: `issued` (DCAT dct:issued) as the date; the publisher, an
    organisation, only for doimetadata. No persons: the portal has contact points, not authors."""
    out = {}
    m = re.match(r"^\d{4}(-\d{2}){0,2}", str(res.get("issued") or ""))
    if m:
        out["datePublished"] = m.group(0)
    pub = res.get("publisher")
    pub = pub.get("name") if isinstance(pub, dict) else pub
    if isinstance(pub, str) and pub.strip():
        out["publisher"] = pub.strip()
    return out


def plausible_date(value: str, today: Optional[dt.date] = None) -> bool:
    """A publication date from 1500 up to today. Registries also hold future dates (embargo ends,
    typos: Mendeley Data 2027, DANS 2028) and Buddhist-calendar years (NRCT 2565 = 2022)."""
    today = today or dt.date.today()
    m = re.match(r"^(\d{4})(?:-(\d{2}))?(?:-(\d{2}))?$", value or "")
    if not m or int(m.group(1)) < 1500:
        return False
    parts = [int(x) for x in m.groups() if x]
    return tuple(parts) <= (today.year, today.month, today.day)[:len(parts)]


def clean_fields(fields: dict) -> dict:
    """Drop an implausible date, so the next source can give one."""
    if "datePublished" in fields and not plausible_date(fields["datePublished"]):
        fields = {k: v for k, v in fields.items() if k != "datePublished"}
    return fields


def patch_object(obj: dict, fields: dict, wanted: List[str]) -> Tuple[dict, List[str]]:
    """Add the wanted fields that are still missing. Returns (new object, keys added)."""
    new, added = dict(obj), []
    for f in wanted:
        v = fields.get(f)
        if not v:
            continue
        if f == "datePublished":
            new[f] = v
        elif f == "author":
            new[f] = [{"@type": "Person", "name": n} for n in v]
        else:
            continue
        added.append(f)
    return new, added


# ---------------------------------------------------------------------------------- HTTP
class Pace:
    def __init__(self, per_sec: float):
        self.interval, self.next = 1.0 / per_sec, 0.0

    def wait(self):
        if not _PACING:
            return
        now = time.monotonic()
        if self.next > now:
            time.sleep(self.next - now)
        self.next = max(now, self.next) + self.interval


_session = requests.Session()
_session.mount("https://", HTTPAdapter(max_retries=Retry(
    total=4, connect=1, read=2, status=4, backoff_factor=float(os.environ.get("DOI_COMPLETER_BACKOFF", "1")),
    status_forcelist=(429, 500, 502, 503, 504), allowed_methods=frozenset({"GET"}), respect_retry_after_header=True,
    raise_on_status=False)))
_pace = {k: Pace(v) for k, v in PER_SEC.items()}
_pace["openaire_id"] = _pace["openaire"]


def _get_json(source: str, url: str, params) -> Optional[dict]:
    _pace[source].wait()
    try:
        r = _session.get(url, params=params, headers=HEADERS, timeout=TIMEOUT)
    except requests.exceptions.RequestException as e:
        print(f"  [{source}] request failed: {type(e).__name__}")
        return None
    if r.status_code != 200:
        print(f"  [{source}] HTTP {r.status_code} for a batch")
        return None
    try:
        return r.json()
    except ValueError:
        return None


def _dataeuropa(keys: List[str]) -> Tuple[Dict[str, dict], set]:
    """One request per dataset. 404 = withdrawn from the portal: an answer (nothing), cached like a DOI no
    registry has. Other errors: failed, asked again next run."""
    found, failed = {}, set()
    for k in keys:
        _pace["dataeuropa"].wait()
        try:
            # no custom User-Agent: the portal's firewall answers 403 to "MissionSoilHarvester/1.0 ..." (with
            # or without mailto) and 200 to the library default "python-requests/x" (checked 2026-12-18)
            r = _session.get(f"{DATAEUROPA_DATASETS_API}/{quote(k.split(':', 1)[1], safe='~')}", timeout=TIMEOUT)
        except requests.exceptions.RequestException as e:
            print(f"  [dataeuropa] request failed: {type(e).__name__}")
            failed.add(k)
            continue
        if r.status_code == 404:
            continue
        try:
            res = r.json().get("result") if r.status_code == 200 else None
        except ValueError:
            res = None
        if not isinstance(res, dict):
            print(f"  [dataeuropa] HTTP {r.status_code}")
            failed.add(k)
            continue
        found[k] = clean_fields(dataeuropa_fields(res))
    return found, failed


def lookup(source: str, dois: List[str]) -> Tuple[Dict[str, dict], set]:
    """({key: fields} for keys the source has, set of keys whose request failed). Keys are DOIs, or
    "openaire:<id>" for openaire_id, "dataeuropa:<id>" for dataeuropa."""
    if source == "dataeuropa":
        return _dataeuropa(dois)
    if source == "openaire_id":
        params = [("id", k.split(":", 1)[1]) for k in dois] + [("pageSize", 100)]
        body = _get_json(source, OPENAIRE_API, params)
        items = [] if body is None else body.get("results") or []
        found = {"openaire:" + r["id"]: openaire_fields(r) for r in items if isinstance(r, dict) and r.get("id")}
    elif source == "crossref":
        params = {"filter": ",".join("doi:" + d for d in dois), "rows": len(dois), "mailto": CONTACT,
                  "select": "DOI,author,publisher,issued,published,published-print,published-online"}
        body = _get_json(source, CROSSREF_WORKS_API, params)
        items = [] if body is None else (body.get("message") or {}).get("items") or []
        found = {doi_key(w.get("DOI")): crossref_fields(w) for w in items}
    elif source == "datacite":
        params = {"query": " OR ".join(f'doi:"{d}"' for d in dois), "page[size]": len(dois),
                  "fields[dois]": "doi,creators,publisher,publicationYear,dates"}
        body = _get_json(source, DATACITE_WORKS_API, params)
        items = [] if body is None else body.get("data") or []
        found = {doi_key(w.get("id") or (w.get("attributes") or {}).get("doi")): datacite_fields(w.get("attributes") or {})
                 for w in items}
    else:
        params = [("pid", d) for d in dois] + [("pageSize", 100)]
        body = _get_json(source, OPENAIRE_API, params)
        items = [] if body is None else body.get("results") or []
        hits: Dict[str, list] = {}
        for r in items:                                  # a result can hold several version DOIs
            for p in r.get("pids") or []:
                if isinstance(p, dict) and p.get("scheme") == "doi":
                    hits.setdefault(doi_key(p.get("value")), []).append(r)
        found = {d: openaire_fields(rs[0]) for d, rs in hits.items() if d in set(dois) and len(rs) == 1}
    if body is None:
        return {}, set(dois)
    return {d: clean_fields(f) for d, f in found.items() if d in set(dois)}, set()


# ---------------------------------------------------------------------------------- cache
def load_cache(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except (ValueError, OSError):
        print(f"Cache {path} unreadable: starting empty.")
        return {}


def save_cache(path: Path, cache: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(cache, sort_keys=True, separators=(",", ":")), encoding="utf-8")
    tmp.replace(path)


def is_fresh(entry: Optional[dict], today: dt.date, recheck_days: int) -> bool:
    try:
        return entry is not None and (today - dt.date.fromisoformat(entry.get("checked", ""))).days < recheck_days
    except ValueError:
        return False


# ---------------------------------------------------------------------------------- main
def read_items(cur, source: Optional[str]) -> List[tuple]:
    sql = """SELECT hash, identifier, source, resultobject, date FROM harvest.items
             WHERE resulttype = 'schema.org' AND coalesce(error, '') = ''"""
    args = []
    if source:
        sql += " AND lower(source) = lower(%s)"
        args.append(source)
    cur.execute(sql + " ORDER BY source, identifier, hash", args)
    return cur.fetchall()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--commit", action="store_true", help="Write to harvest.items (default: dry run; the cache is saved in both)")
    ap.add_argument("--limit", type=int, default=0, help="Only the first N items that need completing")
    ap.add_argument("--source", help="Only this harvest source (e.g. openaire)")
    ap.add_argument("--no-openaire", action="store_true",
                    help="Do not ask the OpenAIRE Graph (neither for DOIs nor for OpenAIRE-id items)")
    ap.add_argument("--no-dataeuropa", action="store_true", help="Leave data.europa.eu datasets out")
    ap.add_argument("--recheck-days", type=int, default=30, help="Ask again for DOIs answered longer ago (default 30)")
    ap.add_argument("--ignore-cache", action="store_true", help="Ask every DOI again")
    ap.add_argument("--cache", type=Path, default=DEFAULT_CACHE, help=f"Cache file (default {DEFAULT_CACHE})")
    a = ap.parse_args()

    # Read, then close: the lookups take about 25 minutes for 28,000 DOIs, and on dev a connection
    # left idle in transaction that long was dropped by the network without notice (2026-12-18:
    # the final ROLLBACK then hung on a dead socket). The writes get a fresh connection.
    conn = get_connection()
    cur = conn.cursor()
    print("=" * 84)
    print(f"  DOI COMPLETER (DOIs, OpenAIRE ids, data.europa.eu) -> harvest.items   [{'COMMIT' if a.commit else 'DRY RUN: lookups and cache, DB only read'}]")
    print("=" * 84)

    todo = []                                    # (hash, key, kind, how, obj, wanted)
    seen = Counter()
    for h, ident, src, robj, date_col in read_items(cur, a.source):
        seen["schema.org items"] += 1
        try:
            obj = json.loads(robj) if isinstance(robj, str) else (robj or {})
        except ValueError:
            seen["unreadable JSON"] += 1
            continue
        if not isinstance(obj, dict):
            continue
        key, kind, how = item_key(ident, obj)
        if not key:
            continue
        if is_project(obj):
            seen["projects (skipped)"] += 1
            continue
        seen[f"with a DOI ({how})" if kind == "doi" else f"with {KIND_LABEL[kind]}"] += 1
        wanted = [f for f in missing_fields(obj, date_col) if f in KIND_FIELDS[kind]]
        if wanted:
            todo.append((h, key, kind, how, obj, wanted))
    conn.rollback()
    conn.close()
    if a.limit:
        todo = todo[:a.limit]
    need = Counter(f for *_, w in todo for f in w)
    kinds = Counter(k for _, _, k, *_ in todo)
    print(", ".join(f"{k} {v:,}" for k, v in seen.items()))
    print(f"Items to complete: {len(todo):,} (missing: " + ", ".join(f"{f} {need[f]:,}" for f in FIELDS) + "; by "
          + ", ".join(f"{k} {kinds[k]:,}" for k in SOURCES if kinds[k]) + ")")

    cache = {} if a.ignore_cache else load_cache(a.cache)
    today = dt.date.today()
    wanted_by_doi: Dict[str, set] = {}
    kind_of: Dict[str, str] = {}
    for _, key, kind, _, _, w in todo:
        wanted_by_doi.setdefault(key, set()).update(w)
        kind_of[key] = kind
    ask = sorted(d for d in wanted_by_doi if not is_fresh(cache.get(d), today, a.recheck_days))
    print(f"Distinct DOIs and ids: {len(wanted_by_doi):,}; answered within {a.recheck_days} days (cache): "
          f"{len(wanted_by_doi) - len(ask):,}; to ask: {len(ask):,}")

    # lookups, CHUNK DOIs at a time: each source only for DOIs that still miss a wanted field.
    # The publisher is kept when a source gives it, but never makes another source be asked.
    failed: set = set()
    unasked = {d for d in ask if kind_of[d] == "doi" and not BATCHABLE.match(d)}   # a comma, quote or space: cannot go into a list query
    if unasked:
        print(f"  {len(unasked):,} DOIs cannot go into a list query (comma, quote, |, space): not asked, not cached")
    off = ({"openaire", "openaire_id"} if a.no_openaire else set()) | ({"dataeuropa"} if a.no_dataeuropa else set())
    sources = [s for s in ("crossref", "datacite", "openaire", "openaire_id", "dataeuropa") if s not in off]
    asked, had = Counter(), Counter()
    askable = [d for d in ask if d not in unasked]
    for c0 in range(0, len(askable), CHUNK):
        block = askable[c0:c0 + CHUNK]
        answers: Dict[str, dict] = {d: {} for d in block}  # doi -> {field: (value, source)}
        for source in sources:
            pending = [d for d in block if source in SOURCES[kind_of[d]] and d not in failed
                       and wanted_by_doi[d] - set(answers[d])]
            asked[source] += len(pending)
            for i in range(0, len(pending), BATCH[source]):
                found, err = lookup(source, pending[i:i + BATCH[source]])
                failed |= err
                for d, fields in found.items():
                    for f, v in fields.items():
                        if (f in wanted_by_doi[d] or f == "publisher") and f not in answers[d]:
                            answers[d][f] = (v, source)
                    had[source] += bool(fields)
        for d in block:
            if d not in failed:
                cache[d] = {"checked": today.isoformat(),
                            "fields": {f: v for f, (v, _) in answers[d].items()},
                            "sources": {f: s for f, (_, s) in answers[d].items()}}
        save_cache(a.cache, cache)
        print(f"Progress: {min(c0 + CHUNK, len(askable))}/{len(askable)} DOIs and ids (cache saved)", flush=True)
    for source in sources:
        print(f"  {source:<9} asked {asked[source]:,}, had {had[source]:,}")
    if failed:
        print(f"  {len(failed):,} DOIs or ids had a failed request: not cached, asked again next run")

    # apply
    updates, added = [], Counter()
    for h, key, kind, how, obj, wanted in todo:
        entry = cache.get(key)
        if not entry or not entry.get("fields"):
            continue
        new, keys = patch_object(obj, entry["fields"], wanted)
        if keys:
            added.update(keys)
            meta = ({"doi": key, "doi_from": how} if kind == "doi" else
                    {"id": key.split(":", 1)[1], "id_scheme": ID_SCHEME[kind], "id_from": how})
            meta.update({"completed": today.isoformat(), "sources": {k: entry["sources"].get(k) for k in keys}})
            if entry["fields"].get("publisher"):
                meta["publisher"] = entry["fields"]["publisher"]
                meta["sources"]["publisher"] = entry["sources"].get("publisher")
            updates.append((h, json.dumps(new, ensure_ascii=False), json.dumps(meta)))
    print(f"\nItems completed: {len(updates):,} (" + ", ".join(f"{f} {added[f]:,}" for f in FIELDS) + ")")

    if not a.commit:
        print(f"DRY RUN finished: nothing written to the DB (cache {a.cache}: {len(cache):,} DOIs). Use --commit to apply.")
        return 0

    conn = get_connection()
    conn.autocommit = False
    cur = conn.cursor()
    for i in range(0, len(updates), 500):
        execute_values(cur, """UPDATE harvest.items h SET resultobject = u.robj, doimetadata = u.meta
                               FROM (VALUES %s) AS u(hash, robj, meta) WHERE h.hash = u.hash""",
                       updates[i:i + 500], page_size=500)
        conn.commit()
    conn.close()
    print(f"COMMITTED: {len(updates):,} items updated; cache {a.cache} ({len(cache):,} DOIs).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
