from app.services.name_match import (
    SUGGEST_AT,
    best_match,
    normalize,
    resolve_matches,
    score,
)

PARTIES = [
    "VADHWANI TRADERS-NARSINGHPUR",
    "MUKESH HARDWARE INDORE",
    "RPGH INTERIOR PRODUCTS PVT.LTD.BETUL",
    "DREAM PLYWOOD KATNI",
    "DREAM DECOR BHOPAL",
    "Ply Planet",
]


def test_normalize_drops_case_punctuation_and_trade_words():
    assert normalize("M/s. Ply-Planet Pvt. Ltd.") == "PLY PLANET"
    # "&" and "AND" are the same, so both are dropped.
    assert normalize("A & B Traders") == normalize("A and B") == "A B"
    # A name made only of trade words keeps them rather than vanishing.
    assert normalize("Hardware Traders") == "HARDWARE TRADERS"


def test_score_uses_location_because_tally_names_carry_the_town():
    without = score("Vadhwani Traders", "VADHWANI TRADERS-NARSINGHPUR")
    with_town = score(
        "Vadhwani Traders", "VADHWANI TRADERS-NARSINGHPUR", "Narsinghpur"
    )
    assert with_town == 100
    assert without >= SUGGEST_AT


def test_score_ignores_word_order_and_is_low_for_strangers():
    assert score("Planet Ply", "Ply Planet") == 100
    assert score("Sharma Sunmica", "DREAM PLYWOOD KATNI") < SUGGEST_AT


def test_best_match_skips_rejected_parties():
    first = best_match("Dream Plywood", "Katni", PARTIES)
    assert first.party_name == "DREAM PLYWOOD KATNI"
    second = best_match(
        "Dream Plywood", "Katni", PARTIES, exclude={"DREAM PLYWOOD KATNI"}
    )
    assert second is None or second.party_name != "DREAM PLYWOOD KATNI"


def _resolve(retailers, decisions=()):
    rows = [
        {"retailer": r, "location": loc, "records": 1} for r, loc in retailers
    ]
    return {m["retailer"]: m for m in resolve_matches(rows, PARTIES, list(decisions))}


def test_exact_names_link_automatically():
    m = _resolve([("ply planet", None)])["ply planet"]
    assert (m["status"], m["party_name"], m["confidence"]) == (
        "exact", "Ply Planet", 100
    )


def test_close_names_are_only_suggested():
    m = _resolve([("Mukesh Hardware", "Indore")])["Mukesh Hardware"]
    assert m["status"] == "suggested"
    assert m["party_name"] == "MUKESH HARDWARE INDORE"
    assert m["confidence"] >= SUGGEST_AT


def test_unknown_names_are_unmatched():
    m = _resolve([("Totally Unknown Shop", "Nowhere")])["Totally Unknown Shop"]
    assert m["status"] == "unmatched"
    assert m["party_name"] is None


def test_confirmation_wins_over_any_suggestion():
    m = _resolve(
        [("Mukesh Hardware", "Indore")],
        [{"retailer": "Mukesh Hardware", "party_name": "DREAM DECOR BHOPAL",
          "status": "confirmed"}],
    )["Mukesh Hardware"]
    assert (m["status"], m["party_name"]) == ("confirmed", "DREAM DECOR BHOPAL")


def test_rejection_stops_suggestion_and_exact_link():
    decisions = [
        {"retailer": "Mukesh Hardware", "party_name": "MUKESH HARDWARE INDORE",
         "status": "rejected"},
        {"retailer": "Ply Planet", "party_name": "Ply Planet",
         "status": "rejected"},
    ]
    out = _resolve([("Mukesh Hardware", "Indore"), ("Ply Planet", None)],
                   decisions)
    assert out["Mukesh Hardware"]["party_name"] != "MUKESH HARDWARE INDORE"
    assert out["Mukesh Hardware"]["rejected"] == ["MUKESH HARDWARE INDORE"]
    assert out["Ply Planet"]["status"] != "exact"
    assert out["Ply Planet"]["party_name"] != "Ply Planet"


def test_trade_words_dont_make_different_businesses_identical():
    # Both clean to "AGRAWAL"; the full names still tell them apart.
    parties = ["AGRAWAL HARDWARE STORE", "AGRAWAL ENTERPRISES GWALIOR"]
    m = best_match("Agrawal Enterprises", None, parties)
    assert m.party_name == "AGRAWAL ENTERPRISES GWALIOR"
    assert m.confidence < 100
    assert score("Agrawal Enterprises", "AGRAWAL HARDWARE STORE") < 80


def test_a_shared_town_or_surname_alone_is_not_a_match():
    parties = ["BAIRAGI MICA HOUSE BHOPAL", "VANITA SHARMA"]
    assert best_match("Sharma Sunmica", "Bhopal", parties) is None or (
        best_match("Sharma Sunmica", "Bhopal", parties).confidence < SUGGEST_AT
    )


def test_typos_still_match():
    m = best_match("Vadwani Traders", "Narsinghpur", PARTIES)
    assert m.party_name == "VADHWANI TRADERS-NARSINGHPUR"
    assert m.confidence >= 90
