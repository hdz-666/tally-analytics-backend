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
    text = name.upper().replace("&", " AND ")
    return re.sub(r"[^A-Z0-9]+", " ", text).split()


def normalize(name: str) -> str:
    """Upper-case words, punctuation gone, & as AND, noise words dropped."""
    words = _words(name)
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
    """The highest-scoring party, skipping rejected ones. Only parties
    whose name shares a word start (first 3 letters) with the retailer's
    name are scored — not its town, which many parties share — keeping
    this fast with thousands of parties and tolerant of typos."""
    starts = _starts(retailer)
    best: Candidate | None = None
    for party in parties:
        if party in exclude:
            continue
        if starts and not starts & _starts(party):
            continue
        s = score(retailer, party, location)
        if best is None or s > best.confidence:
            best = Candidate(party, s)
    return best


def resolve_matches(
    retailers: list[dict],
    parties: list[str],
    decisions: list[dict],
) -> list[dict]:
    """How each retailer links to a party, in this order:

    1. an admin's confirmation           -> confirmed (linked)
    2. the same name as a Tally party    -> exact (linked), unless rejected
    3. the best fuzzy match ≥ SUGGEST_AT -> suggested (not linked yet)
    4. nothing close enough              -> unmatched

    retailers are dicts with retailer, location and records; decisions are
    dicts with retailer, party_name and status (confirmed | rejected).
    """
    by_upper = {p.strip().upper(): p for p in parties}
    confirmed: dict[str, str] = {}
    rejected: dict[str, set[str]] = {}
    for d in decisions:
        if d["status"] == "confirmed":
            confirmed[d["retailer"]] = d["party_name"]
        else:
            rejected.setdefault(d["retailer"], set()).add(d["party_name"])

    out = []
    for r in retailers:
        name, location = r["retailer"], r.get("location")
        no = rejected.get(name, set())
        row = {
            "retailer": name,
            "location": location,
            "records": r["records"],
            "rejected": sorted(no),
            "party_name": None,
            "confidence": None,
            "status": "unmatched",
        }
        exact = by_upper.get(name.strip().upper())
        if name in confirmed:
            row.update(
                party_name=confirmed[name], confidence=100, status="confirmed"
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
