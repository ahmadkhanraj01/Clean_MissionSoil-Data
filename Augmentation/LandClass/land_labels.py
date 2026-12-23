"""
land_labels.py  (used by step 45, classify_land.py)
--------------------------------------------------------------------------------
1. labels_from_scores: turns a record's class probabilities into the row stored in
   validate.record_landcover / record_landuse. A class is selected when its probability
   is >= the threshold of its level AND (Level 2/3) its parent class is selected. The
   `codes` are the deepest selected classes (selected, with no selected sub-class).
   Same rule as the original classifier's export.py.

2. ScoreCache: every probability the model returned, so a record is classified (and
   paid for) once per settings fingerprint. One CSV per taxonomy and fingerprint:
       data/landclass/<taxonomy>_<fingerprint>.csv   key, level, code, parent, prob, run_id
   `key` is the record's identifier, normalised like step 47 does (DOI URL prefix, case,
   trailing `.,;`), so the cache survives a rebuild that gives the records new ids.
   A record whose identifier is empty is keyed `id:<uuid>`.
--------------------------------------------------------------------------------
"""
from __future__ import annotations

import csv
from pathlib import Path

from common.record_keys import norm_key

CACHE_COLUMNS = ["key", "level", "code", "parent", "prob", "run_id"]


def record_key(record_id: str, identifier: str | None) -> str:
    return norm_key(identifier) if identifier and identifier.strip() else f"id:{record_id}"


def labels_from_scores(scores, thresholds: dict[int, float]) -> dict | None:
    """scores: iterable of (level, code, parent, prob). Returns the label row, or None
    when nothing is selected (such a record gets no row)."""
    by_code = {}
    for level, code, parent, prob in scores:          # a repeated code: the last score wins
        by_code[code] = (int(level), code, parent or "", float(prob))
    chosen: set[str] = set()
    for level in sorted({v[0] for v in by_code.values()}):
        for lv, code, parent, prob in by_code.values():
            if lv == level and prob >= thresholds.get(level, 0.5) and (level == 1 or parent in chosen):
                chosen.add(code)
    sel = sorted((v for v in by_code.values() if v[1] in chosen), key=lambda v: (v[0], v[1]))
    if not sel:
        return None
    has_child = {v[2] for v in sel}
    deepest = [v for v in sel if v[1] not in has_child]
    return {
        "codes": [v[1] for v in deepest],
        "probabilities": [f"{v[1]}={v[3]:.2f}" for v in deepest],
        "l1_codes": [v[1] for v in sel if v[0] == 1],
        "l2_codes": [v[1] for v in sel if v[0] == 2],
        "l3_codes": [v[1] for v in sel if v[0] == 3],
        "n_labels": len(deepest),
    }


class ScoreCache:
    """{key: [(level, code, parent, prob)]} plus the run id that produced each key."""

    def __init__(self, cache_dir: Path, taxonomy: str, fp: str):
        self.path = Path(cache_dir) / f"{taxonomy}_{fp}.csv"
        self.scores: dict[str, dict[str, tuple]] = {}
        self.run_ids: dict[str, str] = {}
        if self.path.exists():
            with open(self.path, newline="", encoding="utf-8") as f:
                for r in csv.DictReader(f):
                    self.scores.setdefault(r["key"], {})[r["code"]] = (int(r["level"]), r["code"], r["parent"], r["prob"])
                    self.run_ids[r["key"]] = r["run_id"]

    def __contains__(self, key: str) -> bool:
        return key in self.scores

    def __len__(self) -> int:
        return len(self.scores)

    def get(self, key: str) -> list[tuple]:
        return list(self.scores.get(key, {}).values())

    def add(self, rows: list[tuple], run_id: str) -> int:
        """rows: (key, level, code, parent, prob). Appends keys not stored yet, whole key at a time.
        Returns the number of keys added."""
        new: dict[str, list[tuple]] = {}
        for key, level, code, parent, prob in rows:
            if key not in self.scores:
                new.setdefault(key, []).append((int(level), code, parent or "", str(prob)))
        if not new:
            return 0
        self.path.parent.mkdir(parents=True, exist_ok=True)
        first = not self.path.exists()
        with open(self.path, "a", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            if first:
                w.writerow(CACHE_COLUMNS)
            for key, items in new.items():
                for level, code, parent, prob in items:
                    w.writerow([key, level, code, parent, prob, run_id])
                    self.scores.setdefault(key, {})[code] = (level, code, parent, prob)
                self.run_ids[key] = run_id
        return len(new)
