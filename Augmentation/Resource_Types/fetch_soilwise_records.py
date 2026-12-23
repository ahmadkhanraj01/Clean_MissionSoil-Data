"""
Step 17: download the whole SoilWise catalogue (OGC API - Features) into data/OGC_records.json.

Step 19 compares our resource types with this file. The download has no type filter: a search by
type cannot find the records that have no type.

The old file is replaced only by a complete download. Otherwise it is kept and the script exits 1.

    python Augmentation/Resource_Types/fetch_soilwise_records.py
"""
# --- Clean_MissionSoil-Data bootstrap: repo root on sys.path, .env loaded by common.db ---
import sys as _sys, pathlib as _pl
_ROOT = next(p for p in _pl.Path(__file__).resolve().parents if (p / "common" / "db.py").is_file())
if str(_ROOT) not in _sys.path:
    _sys.path.insert(0, str(_ROOT))
from common.db import DATA_DIR  # noqa: E402  (loads .env)
# --------------------------------------------------------------------------------------------
import json
import os
import time

import requests

from common.config import CATALOGUE_ITEMS_URL, PAGE_LIMIT, REQUEST_DELAY

OUTPUT_FILE = os.path.join(DATA_DIR, "OGC_records.json")
HEADERS = {"User-Agent": "SoilwiseHarvester/1.0", "Accept": "application/json"}
PAGE_TRIES = 4      # one network hiccup must not lose the whole download
RETRY_WAIT = 5      # seconds, times the attempt number
MIN_UNIQUE = 0.99   # records can move between pages during the download; more repeats than this is a fault


def fetch_page(offset):
    """One page of the catalogue. Raises RequestException after PAGE_TRIES failures."""
    params = {"f": "json", "limit": PAGE_LIMIT, "offset": offset}
    for attempt in range(1, PAGE_TRIES + 1):
        try:
            response = requests.get(CATALOGUE_ITEMS_URL, params=params, headers=HEADERS, timeout=30)
            response.raise_for_status()
            return response.json()
        except requests.exceptions.RequestException as e:
            if attempt == PAGE_TRIES:
                raise
            print(f"  offset {offset}: {type(e).__name__}, trying again ({attempt}/{PAGE_TRIES})")
            time.sleep(RETRY_WAIT * attempt)


def stop(reason):
    raise SystemExit(f"Error: {reason}. '{OUTPUT_FILE}' was not changed.")


def fetch_catalogue():
    """All records of the catalogue, each id once. Exits 1 if the download is not complete."""
    records, offset, total = {}, 0, None
    while total is None or offset < total:
        try:
            page = fetch_page(offset)
        except requests.exceptions.RequestException as e:
            stop(f"catalogue download failed after {offset} of {total or 'unknown'} records: {e}")
        total = page.get("numberMatched") or 0
        features = page.get("features") or []
        if not features:
            break
        records.update((f["id"], f) for f in features)
        offset += len(features)
        if offset % (PAGE_LIMIT * 20) == 0 or offset >= total:
            print(f"  {offset:,} / {total:,} records", flush=True)
        time.sleep(REQUEST_DELAY)

    if not total:
        stop("the catalogue returned no records")
    if offset < total:
        stop(f"the catalogue stopped after {offset} of {total} records")
    if len(records) < total * MIN_UNIQUE:
        stop(f"the catalogue repeated records: only {len(records)} of {total} are different")
    if len(records) < offset:
        print(f"  WARNING: {offset - len(records)} repeated records dropped")
    return list(records.values())


def main():
    print(f"Downloading the SoilWise catalogue: {CATALOGUE_ITEMS_URL}")
    records = fetch_catalogue()
    os.makedirs(os.path.dirname(OUTPUT_FILE), exist_ok=True)
    tmp = OUTPUT_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"features": records}, f, ensure_ascii=False, indent=2)
    os.replace(tmp, OUTPUT_FILE)
    print(f"Saved {len(records):,} records to '{OUTPUT_FILE}'")


if __name__ == "__main__":
    main()
