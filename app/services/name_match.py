"""Fuzzy matching of folder-record retailer names to Tally party names.

Folder records store the retailer as free text, Tally has its own ledger
names, and nothing links the two. Names are cleaned (case, punctuation,
legal and trade words) and then scored with the standard library's
SequenceMatcher, so no extra dependency is needed.
"""

import re
from dataclasses import dataclass
from difflib import SequenceMatcher

# Words that say what kind of business it is, not which one.
_NOISE = {
    "M", "S", "MS", "THE", "AND", "CO", "COMPANY", "PVT", "PRIVATE", "LTD",
    "LIMITED", "LLP", "INC", "FIRM", "TRADERS", "TRADER", "TRADING",
    "ENTERPRISES", "ENTERPRISE", "AGENCY", "AGENCIES", "STORE", "STORES",
    "SHOP", "HOUSE", "CENTRE", "CENTER", "CORPORATION", "SUPPLIERS",
    "SUPPLIER", "SALES", "DISTRIBUTORS", "H", "W", "HW", "HARDWARE",
}

SUGGEST_AT = 60  # % confidence from which a match is offered for review


def _words(name: str) -> list[str]:
    """Upper-case words without punctuation. Runs of initials are joined,
    so "M.P. PLY", "M P PLY" and "MP PLY" all read MP PLY (and "M/S"
    reads MS, a noise word)."""
    text = name.upper().replace("&", " AND ")
    words: list[str] = []
    in_initials = False  # is words[-1] made only of single letters?
    for w in re.sub(r"[^A-Z0-9]+", " ", text).split():
        initial = len(w) == 1 and w.isalpha()
        if initial and in_initials:
            words[-1] += w
        else:
            words.append(w)
            in_initials = initial
    return words


# Spellings that name the same thing in party names.
_SAME = {
    "PLYWOOD": "PLY", "PLYWOODS": "PLY", "PLYWOO": "PLY",
    "VEENER": "VENEER", "VENEERS": "VENEER",
    "DECORE": "DECOR", "DECORS": "DECOR",
    "LAMINATES": "LAMINATE", "EMPORIOM": "EMPORIUM",
}


def normalize(name: str) -> str:
    """Upper-case words, punctuation gone, & as AND, noise words dropped,
    common variants (PLYWOOD/PLY, VEENER/VENEER) made the same."""
    words = [_SAME.get(w, w) for w in _words(name)]
    kept = [w for w in words if w not in _NOISE]
    # A name made only of noise words ("SHREE TRADERS" → keep something).
    return " ".join(kept or words)


def _ratio(a: str, b: str) -> float:
    return SequenceMatcher(None, a, b).ratio()


def _similar(a: list[str], b: list[str]) -> float:
    """Text similarity of two word lists, ignoring word order."""
    if not a or not b:
        return 0.0
    return max(
        _ratio(" ".join(a), " ".join(b)),
        _ratio(" ".join(sorted(a)), " ".join(sorted(b))),
    )


def score(retailer: str, party: str, location: str | None = None) -> int:
    """Confidence 0–100 that the retailer is this Tally party.

    Tally names often end in the town ("VADHWANI TRADERS-NARSINGHPUR"), so
    the retailer's location words are taken off the party name before the
    names are compared, and a matching town adds a little on top — but
    only when the names already look alike, so a shared town alone never
    makes a match.

    The cleaned names (trade words dropped) carry most of the weight, the
    full names the rest, so "AGRAWAL ENTERPRISES" and "AGRAWAL HARDWARE
    STORE" don't look identical just because both clean to "AGRAWAL".
    """
    town = set(_words(location or "")) - _NOISE
    p_full = _words(party)
    p_core_full = [w for w in p_full if w not in town] or p_full
    p_core = normalize(" ".join(p_core_full)).split()
    r_full = _words(retailer)
    r = normalize(retailer).split()
    if not r or not p_core:
        return 0

    name = _similar(r, p_core)
    if set(r) <= set(p_core) and (len(r) >= 2 or len(r[0]) >= 6):
        # Every word of the retailer's name is in the party's name.
        name = max(name, 0.85 + 0.15 * len(set(r)) / len(set(p_core)))
    full = _similar(r_full, p_core_full)
    # Each word of the retailer's name needs a close word in the party's
    # name: "SHARMA SUNMICA" is not "VANITA SHARMA" just for the surname.
    coverage = sum(max(_ratio(w, x) for x in p_core) for w in r) / len(r)
    s = (0.6 * name + 0.4 * full) * coverage
    if len(r) == 1 and full < 0.9:
        # One distinctive word (often a surname) is weak evidence; cap it,
        # higher the closer the full names are.
        s = min(s, 0.6 + 0.2 * full)
    if town and name >= 0.7 and town <= set(p_full):
        s += 0.1
    return min(100, round(s * 100))


@dataclass(frozen=True)
class Candidate:
    party_name: str
    confidence: int


def _starts(name: str) -> set[str]:
    return {w[:3] for w in normalize(name).split() if len(w) >= 3}


def best_match(
    retailer: str,
    location: str | None,
    parties: list[str],
    exclude: set[str] = frozenset(),
) -> Candidate | None:
    """The highest-scoring party, skipping rejected ones."""
    top = top_matches(retailer, location, parties, exclude, n=1)
    return top[0] if top else None


# A hardware ledger kept beside a shop's main one: "X (H/W)", "X(HW)".
_HW = re.compile(r"\(?\s*\bH\s*/?\s*W\b\s*\)?", re.I)


def _hw_twin_key(party: str) -> str:
    return normalize(_HW.sub(" ", party))


def top_matches(
    retailer: str,
    location: str | None,
    parties: list[str],
    exclude: set[str] = frozenset(),
    n: int = 3,
) -> list[Candidate]:
    """The n best parties, best first, skipping rejected ones.

    First only parties whose name shares a word start (first 3 letters)
    with the retailer's name are scored — not its town, which many parties
    share — which keeps this fast with thousands of parties. If that finds
    nothing worth suggesting (a misspelt first letter: WADHWANI for
    VADHWANI), every party is scored.

    When a shop has a main ledger and a hardware "(H/W)" ledger that score
    about the same, the main one comes first: folders and boxes are
    laminate catalogs.
    """
    starts = _starts(retailer)

    def scored(filtered: bool) -> list[Candidate]:
        out = [
            Candidate(p, score(retailer, p, location))
            for p in parties
            if p not in exclude
            and not (filtered and starts and not starts & _starts(p))
        ]
        out.sort(key=lambda c: (-c.confidence, c.party_name))
        return out

    ranked = scored(filtered=True)
    if not ranked or ranked[0].confidence < SUGGEST_AT:
        ranked = scored(filtered=False)
    if (
        len(ranked) > 1
        and _HW.search(ranked[0].party_name)
        and not _HW.search(ranked[1].party_name)
        # Same shop (same name once "(H/W)" and trade words are dropped),
        # so a moderate score gap from the longer main name is fine.
        and ranked[0].confidence - ranked[1].confidence <= 15
        and _hw_twin_key(ranked[0].party_name)
        == _hw_twin_key(ranked[1].party_name)
    ):
        ranked[0], ranked[1] = ranked[1], ranked[0]
    return ranked[:n]


def resolve_matches(dealers: list[dict], parties: list[str]) -> list[dict]:
    """How each dealer links to a Tally ledger, in this order:

    1. linked by an admin (tally_party set) -> confirmed
    2. the same name as a Tally ledger      -> exact (linked), unless rejected
    3. the best fuzzy match ≥ SUGGEST_AT    -> suggested (not linked yet)
    4. nothing close enough                 -> unmatched

    dealers are dicts with id, ref_id, name, location, records, tally_party
    and rejected_parties (as dealers_repo.get_dealers returns them).
    """
    by_upper = {p.strip().upper(): p for p in parties}
    out = []
    for d in dealers:
        name, location = d["name"], d.get("location")
        no = set(d.get("rejected_parties") or [])
        row = {
            "dealer_id": d["id"],
            "ref_id": d["ref_id"],
            "retailer": name,
            "location": location,
            "records": d["records"],
            "rejected": sorted(no),
            "party_name": None,
            "confidence": None,
            "status": "unmatched",
        }
        exact = by_upper.get(name.strip().upper())
        if d.get("tally_party"):
            row.update(
                party_name=d["tally_party"], confidence=100, status="confirmed"
            )
        elif exact and exact not in no:
            row.update(party_name=exact, confidence=100, status="exact")
        else:
            cand = best_match(name, location, parties, exclude=no)
            if cand and cand.confidence >= SUGGEST_AT:
                row.update(
                    party_name=cand.party_name,
                    confidence=cand.confidence,
                    status="suggested",
                )
        out.append(row)
    return out
