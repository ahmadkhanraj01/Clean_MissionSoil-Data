#!/usr/bin/env python3
"""
detect_duplicates.py
--------------------------------------------------------------------------------
Finds duplicate records in <schema>.records and writes the review file that
clean_and_deduplicate_kh_dev.py reads: data/detected_duplicates_for_review.json.

READ-ONLY on the database. It only writes the JSON file (and a CSV next to it for people).
Nothing is merged or deleted here; that happens in clean_and_deduplicate_kh_dev.py, only with --commit.

Two rules, both deliberately strict (a wrong merge deletes a real record):

  R1  same DOI        The identifiers are the same DOI once case, the doi.org prefix and a
                      trailing version suffix (".v2", "/v3") are removed.
  R2  same work       Same normalised title (at least 25 characters), same resource_type and
                      same publication year, and the group does NOT consist of different DOIs
                      (different DOIs with one title are usually a series, e.g. Zenodo datasets).
                      So at least one record must have a non-DOI identifier (OpenAIRE id, uuid).

Never grouped by title alone: these types are skipped in R2 because equal titles are normal there
(many practices / services / projects share a title but are different things):
  Practice Abstract, Project, Service, Output Management Plan, Event, Best Practices

The winner of a group is the record with a DOI identifier, then the most linked rows, then the
longest abstract. Empty winner columns (abstract, url, license, language, thumbnail) are filled
from the duplicates (the dedup script uses COALESCE, so existing values are never overwritten).

Usage
  python Augmentation/Cleanning-Scripts/detect_duplicates.py            # writes the JSON + CSV
  python Augmentation/Cleanning-Scripts/detect_duplicates.py --out other.json
--------------------------------------------------------------------------------
"""
# --- Clean_MissionSoil-Data bootstrap: repo root on sys.path, .env loaded by common.db ---
import sys as _sys, pathlib as _pl
_ROOT = next(p for p in _pl.Path(__file__).resolve().parents if (p / "common" / "db.py").is_file())
if str(_ROOT) not in _sys.path:
    _sys.path.insert(0, str(_ROOT))
from common.db import DATA_DIR, get_connection, default_schema  # noqa: E402
# --------------------------------------------------------------------------------------------
import argparse
import csv
import json
import re
from collections import Counter, defaultdict

SKIP_R2_TYPES = {"Practice Abstract", "Project", "Service", "Output Management Plan", "Event", "Best Practices"}
FILL_COLUMNS = ["abstract", "url", "license", "language", "thumbnail"]
DOI_RE = re.compile(r"^(?:https?://(?:dx\.)?doi\.org/|doi:)?(10\.\d{4,9}/\S+)$", re.I)
VERSION_RE = re.compile(r"[./-]v\d+$", re.I)
EMPTY_LANG = {"", "unknown"}


def norm_title(t):
    return re.sub(r"[\W_]+", " ", (t or "").casefold()).strip()


def doi_key(identifier):
    """Lower-case DOI without prefix and version suffix, or None if the identifier is not a DOI."""
    m = DOI_RE.match((identifier or "").strip())
    return VERSION_RE.sub("", m.group(1).lower()) if m else None


def find_groups(recs):
    """Pure logic (no database): list of record dicts -> (review groups, csv rows).

    Each record dict needs: id, identifier, title, abstract, resource_type, url, license, language,
    thumbnail, publication_date (a date or None), links (int), sources (list of str).
    """
    by_id = {r["id"]: r for r in recs}

    # union-find over record ids
    parent = {r["id"]: r["id"] for r in recs}
    why = defaultdict(set)

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a, b, rule):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra
        why[a].add(rule); why[b].add(rule)

    # R1: same DOI
    by_doi = defaultdict(list)
    for r in recs:
        k = doi_key(r["identifier"])
        if k:
            by_doi[k].append(r["id"])
    for ids in by_doi.values():
        for other in ids[1:]:
            union(ids[0], other, "R1 same DOI")

    # R2: same title + type + year, not a set of different DOIs
    by_work = defaultdict(list)
    for r in recs:
        nt = norm_title(r["title"])
        if len(nt) >= 25 and r["resource_type"] not in SKIP_R2_TYPES and r["publication_date"]:
            by_work[(nt, r["resource_type"], r["publication_date"].year)].append(r["id"])
    for ids in by_work.values():
        if len(ids) < 2:
            continue
        dois = {doi_key(by_id[i]["identifier"]) for i in ids}
        if None not in dois:      # every record is a DOI: different DOIs with one title = a series, not duplicates
            continue
        for other in ids[1:]:
            union(ids[0], other, "R2 same title, type and year")

    groups = defaultdict(list)
    for r in recs:
        groups[find(r["id"])].append(r["id"])
    groups = [g for g in groups.values() if len(g) > 1]

    def rank(r):
        return (doi_key(r["identifier"]) is not None, r["links"], len(r["abstract"] or ""))

    out, rows = [], []
    for n, ids in enumerate(sorted(groups, key=lambda g: by_id[g[0]]["title"] or ""), 1):
        members = sorted((by_id[i] for i in ids), key=rank, reverse=True)
        win, losers = members[0], members[1:]
        fill = {}
        for col in FILL_COLUMNS:
            if win[col] is None:
                val = next((l[col] for l in losers if l[col] not in (None, "") and
                            not (col == "language" and str(l[col]).lower() in EMPTY_LANG)), None)
                if val is not None:
                    fill[col] = val
        rules = sorted(set().union(*(why[i] for i in ids)))
        srcs = sorted({s for m in members for s in m["sources"]})
        out.append({
            "group_id": n,
            "rules": rules,
            "recommended_winner_record": {k: win[k] for k in ("id", "identifier", "title", "resource_type")},
            "duplicate_records_to_merge_and_remove": [
                {k: l[k] for k in ("id", "identifier", "title", "resource_type")} for l in losers],
            "proposed_resolution_summary": {
                "fields_enriched_from_duplicates": fill,
                "sources_merged": srcs,
            },
        })
        for m in members:
            rows.append({"group_id": n, "role": "winner" if m is win else "remove", "rules": "; ".join(rules),
                         "id": m["id"], "identifier": m["identifier"], "resource_type": m["resource_type"],
                         "publication_year": m["publication_date"].year if m["publication_date"] else "",
                         "sources": "|".join(m["sources"]), "links": m["links"], "title": m["title"]})
    return out, rows


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", default=str(DATA_DIR / "detected_duplicates_for_review.json"))
    args = ap.parse_args()
    schema = default_schema()

    conn = get_connection()
    cur = conn.cursor()
    cur.execute(f"""
        SELECT r.id::text, r.identifier, r.title, r.abstract, r.resource_type, r.url, r.license,
               r.language, r.thumbnail, r.publication_date,
               (SELECT count(*) FROM {schema}.record_source   x WHERE x.record_id = r.id)
             + (SELECT count(*) FROM {schema}.record_person   x WHERE x.record_id = r.id)
             + (SELECT count(*) FROM {schema}.record_subject  x WHERE x.record_id = r.id)
             + (SELECT count(*) FROM {schema}.distributions   x WHERE x.record_id = r.id) AS links,
               COALESCE((SELECT array_agg(s.name ORDER BY s.name) FROM {schema}.record_source rs
                         JOIN {schema}.sources s ON s.id = rs.source_id WHERE rs.record_id = r.id), '{{}}')
        FROM {schema}.records r
    """)
    cols = ["id", "identifier", "title", "abstract", "resource_type", "url", "license", "language",
            "thumbnail", "publication_date", "links", "sources"]
    recs = [dict(zip(cols, row)) for row in cur.fetchall()]
    conn.close()
    print(f"{len(recs):,} records read")
    out, rows = find_groups(recs)

    path = _pl.Path(args.out)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    with open(path.with_suffix(".csv"), "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0].keys()) if rows else ["group_id"])
        w.writeheader(); w.writerows(rows)

    removed = sum(len(g["duplicate_records_to_merge_and_remove"]) for g in out)
    rules = Counter(r for g in out for r in g["rules"])
    print(f"{len(out):,} duplicate groups, {removed:,} records would be merged away; by rule: {dict(rules)}")
    print(f"written: {path}\nwritten: {path.with_suffix('.csv')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
