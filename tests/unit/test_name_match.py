from app.services.name_match import (
    SUGGEST_AT,
    best_match,
    normalize,
    resolve_matches,
    score,
    top_matches,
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


def _resolve(retailers, links=None, rejected=None):
    """retailers: (name, location) pairs; links / rejected: by name."""
    links, rejected = links or {}, rejected or {}
    rows = [
        {"id": i, "ref_id": f"D{i:04d}", "name": r, "location": loc,
         "records": 1, "tally_party": links.get(r),
         "rejected_parties": rejected.get(r, [])}
        for i, (r, loc) in enumerate(retailers, 1)
    ]
    return {m["retailer"]: m for m in resolve_matches(rows, PARTIES)}


def test_exact_names_link_automatically():
    m = _resolve([("ply planet", None)])["ply planet"]
    assert (m["status"], m["party_name"], m["confidence"]) == (
        "exact", "Ply Planet", 100
    )
    assert (m["dealer_id"], m["ref_id"]) == (1, "D0001")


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
        links={"Mukesh Hardware": "DREAM DECOR BHOPAL"},
    )["Mukesh Hardware"]
    assert (m["status"], m["party_name"]) == ("confirmed", "DREAM DECOR BHOPAL")


def test_rejection_stops_suggestion_and_exact_link():
    rejected = {
        "Mukesh Hardware": ["MUKESH HARDWARE INDORE"],
        "Ply Planet": ["Ply Planet"],
    }
    out = _resolve([("Mukesh Hardware", "Indore"), ("Ply Planet", None)],
                   rejected=rejected)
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


def test_initials_are_joined():
    assert normalize("M.P. Ply and Veener") == normalize("MP PLY AND VEENER")
    assert normalize("M P PLYWOOD") == "MP PLY"


def test_spelling_variants_read_the_same():
    assert normalize("Dheeraj Plywood & Veener") == normalize("DHEERAJ PLY VENEER")


def test_misspelt_first_letter_still_finds_the_party():
    # The quick word-start filter misses W/V; the full scan catches it.
    m = best_match("Wadhwani Traders", "Narsinghpur", PARTIES)
    assert m.party_name == "VADHWANI TRADERS-NARSINGHPUR"


def test_main_ledger_comes_before_its_hardware_twin():
    parties = ["KAUSHALYA PLYWOOD SHUJALPUR (H/W)", "KAUSHALYA PLYWOOD SHUJALPUR"]
    top = top_matches("Kaushalya Plywood", "Shujalpur", parties)
    assert [c.party_name for c in top] == [
        "KAUSHALYA PLYWOOD SHUJALPUR", "KAUSHALYA PLYWOOD SHUJALPUR (H/W)"
    ]
