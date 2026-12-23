"""
common/record_keys.py
--------------------------------------------------------------------------------
Matching records across a rebuild. A rebuild of `validate` gives every record a new
id, so rows that point at a record by id are matched again through its identifier.

Used by step 45 (Augmentation/LandClass/classify_land.py: carry-over and score cache)
and step 47 (Migration/relink_metadata_links.py).
--------------------------------------------------------------------------------
"""
import re
from collections import defaultdict

_DOI_PREFIX = re.compile(r"^(https?://)?(dx\.)?doi\.org/", re.I)


def norm_key(identifier: str) -> str:
    """Identifier key that ignores a DOI URL prefix, case and trailing `.,;`."""
    s = _DOI_PREFIX.sub("", identifier.strip())
    return re.sub(r"[.,;]+$", "", s).lower()


def build_id_map(old_rows, new_rows):
    """{old_id: (new_id or None, how)} with how in: same id, exact, normalized, ambiguous, no match.

    old_rows: [(old_id, identifier)] in priority order (the first row of a repeated id wins).
    new_rows: [(new_id, identifier)] of the new records.
    """
    new_ids = {i for i, _ in new_rows}
    exact = defaultdict(set)
    by_key = defaultdict(set)
    for i, ident in new_rows:
        exact[ident].add(i)
        by_key[norm_key(ident)].add(i)
    out = {}
    for old_id, ident in old_rows:
        if old_id in out:
            continue
        if old_id in new_ids:
            out[old_id] = (old_id, "same id")
        elif len(exact.get(ident, ())) == 1:
            out[old_id] = (next(iter(exact[ident])), "exact")
        else:
            hits = by_key.get(norm_key(ident), set())
            out[old_id] = ((next(iter(hits)), "normalized") if len(hits) == 1
                           else (None, "ambiguous") if hits else (None, "no match"))
    return out
