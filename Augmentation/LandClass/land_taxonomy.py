"""
land_taxonomy.py  (used by step 45, classify_land.py)
--------------------------------------------------------------------------------
The LUCAS land cover (A-H, 99 classes) and land use (U1-U4, 52 classes) hierarchies,
read from label_hints.csv, which holds per class: taxonomy, code, level, parent_code,
name, the hint the model sees and whether the class is enabled. The photo-interpretation
-only classes Bx0/Bx1/Bx2 are disabled: text cannot show them.

Ported from K2X/landcover-landuse-classifier (landclass/config.py, taxonomy.py, cache.py).
The settings and the fingerprint formula are unchanged, so a score cache made by that
classifier for the same settings has the same fingerprint here (see classify_land.py
--seed-run).
--------------------------------------------------------------------------------
"""
from __future__ import annotations

import csv
import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path

HERE = Path(__file__).resolve().parent
LABEL_HINTS_FILE = HERE / "label_hints.csv"

# One entry per taxonomy: display name and the task instruction given to the model.
TAXONOMIES = {
    "landcover": {
        "name": "Land cover",
        "instruction": "Land cover types studied or described in this research record",
    },
    "landuse": {
        "name": "Land use",
        "instruction": "Land use types studied or described in this research record",
        # Yes/no screen before classifying: records answered "no" get no land use label.
        "gate": ("Does this record concern land that is actually used (for example for farming, grazing, forestry, "
                 "mining, industry, infrastructure, recreation or settlement) or that is unused or abandoned, "
                 "rather than being only a laboratory, general soil-science, climate, model or policy topic?"),
    },
}

EXPLORE_THRESHOLD = 0.50   # descend into a branch when its probability >= this
MAX_LEVEL = 3
GATE_THRESHOLD = 0.50      # land use: records with a gate score below this get no label
THRESHOLDS = {1: 0.60, 2: 0.50, 3: 0.50}   # a class is a label at or above these (and its parent is one)


def clean_label(text: str) -> str:
    """Collapse whitespace in a label or hint."""
    return re.sub(r"\s+", " ", str(text)).strip(" ,")


@dataclass
class Node:
    taxonomy: str
    code: str
    level: int
    name: str
    parent: str | None
    hint: str = ""
    enabled: bool = True
    children: list[str] = field(default_factory=list)

    @property
    def label(self) -> str:
        return clean_label(self.name)


@dataclass
class Taxonomy:
    key: str
    name: str
    instruction: str
    nodes: dict[str, Node]

    def roots(self) -> list[Node]:
        return [n for n in self.nodes.values() if n.level == 1 and n.enabled]

    def children(self, code: str) -> list[Node]:
        return [self.nodes[c] for c in self.nodes[code].children if self.nodes[c].enabled]

    def description(self, node: Node) -> str | None:
        """Hint if set, otherwise a list of the node's sub-classes."""
        if node.hint and node.hint.strip():
            return clean_label(node.hint)
        kids = self.children(node.code)
        if kids:
            return clean_label("includes " + ", ".join(k.name for k in kids))
        return None


def load_hints(path: Path = LABEL_HINTS_FILE) -> list[dict]:
    """Rows of label_hints.csv in file order; level as int, enabled as bool."""
    with open(path, newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    for r in rows:
        r["level"] = int(r["level"])
        r["parent_code"] = r.get("parent_code") or ""
        r["hint"] = r.get("hint") or ""
        r["enabled"] = str(r.get("enabled", "")).strip().lower() in ("true", "1", "yes")
    return rows


def build_taxonomy(key: str, hints: list[dict] | None = None) -> Taxonomy:
    hints = load_hints() if hints is None else hints
    nodes: dict[str, Node] = {}
    for r in hints:
        if r["taxonomy"] != key:
            continue
        nodes[r["code"]] = Node(taxonomy=key, code=r["code"], level=r["level"], name=r["name"],
                                parent=r["parent_code"] or None, hint=r["hint"], enabled=r["enabled"])
    for n in nodes.values():
        if n.parent and n.parent in nodes:
            nodes[n.parent].children.append(n.code)
    meta = TAXONOMIES[key]
    return Taxonomy(key=key, name=meta["name"], instruction=meta["instruction"], nodes=nodes)


def type_rows(key: str, hints: list[dict] | None = None) -> list[tuple]:
    """(code, level, parent_code, name) for validate.<key>_types, parents before children."""
    hints = load_hints() if hints is None else hints
    rows = [(r["code"], r["level"], r["parent_code"] or None, r["name"]) for r in hints if r["taxonomy"] == key]
    return sorted(rows, key=lambda r: (r[1], r[0]))


# -------------------------------------------------------------------------------- cache key
def gate_key(key: str, threshold: float | None) -> str | None:
    """Identifies the gate (question, prompt, threshold) of a taxonomy; None when it has none."""
    from land_engine import GATE_PROMPT
    question = TAXONOMIES[key].get("gate")
    if not question or threshold is None:
        return None
    return hashlib.sha1(f"{question}|{GATE_PROMPT}|{round(float(threshold), 4)}".encode()).hexdigest()[:10]


def fingerprint(key: str, hints: list[dict], model: str, explore: float = EXPLORE_THRESHOLD,
                max_level: int = MAX_LEVEL, gate: str | None = None) -> str:
    """What changes the answer: model, explore threshold, depth, gate and the label
    names/hints/enabled flags. Same formula as the original classifier's cache.py."""
    rows = sorted((r for r in hints if r["taxonomy"] == key), key=lambda r: (r["level"], r["code"]))
    fields = {"model": model, "explore": round(float(explore), 4), "max_level": int(max_level),
              "hints": [[r["code"], r["name"], r["hint"], str(r["enabled"])] for r in rows]}
    if gate:   # only added when used, so fingerprints without a gate stay unchanged
        fields["gate"] = gate
    return hashlib.sha1(json.dumps(fields).encode()).hexdigest()[:12]
