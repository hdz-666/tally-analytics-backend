from datetime import date, datetime

import pandas as pd
import pytest

from app.scripts.import_distribution_log import import_keys, parse_rows

HEADER = [
    "No.", "Date Sent", "Category Name", "Retailer Name", "Location",
    "Folders", "Boxes", "Type", "Qty", "Returned", "Status",
]


def sheet(*rows, title=True):
    lines = []
    if title:
        lines += [["Distribution Log"] + [None] * 10, [None] * 11]
    lines += [HEADER, *rows]
    return pd.DataFrame(lines, dtype=object)


def test_parses_rows_below_a_title_block():
    records, problems = parse_rows(sheet(
        [1, datetime(2025, 12, 2), "ZURICH SEASON 8", "PLY AND HARDWARE",
         "AALAPURA", 1, 0, "FOLDER", 1, "—", "RECEIVED"],
        [2, "02-12-2025", "VINTEX BOX", "PLY AND HARDWARE", "AALAPURA",
         0, 1, "BOX", 1, None, "RECEIVED"],
    ))
    assert problems == []
    assert [(r.catalog, r.type, r.qty, r.status) for r in records] == [
        ("ZURICH SEASON 8", "folder", 1, "received"),
        ("VINTEX BOX", "box", 1, "received"),
    ]
    # text dates are day-first
    assert records[1].sent_on == date(2025, 12, 2)


def test_row_with_folders_and_boxes_splits_in_two():
    records, _ = parse_rows(sheet(
        [1, datetime(2026, 2, 4), "COLOR STORY", "JAINA FOAM", "AARON",
         2, 3, "", 5, "", "RECEIVED"],
    ))
    assert [(r.type, r.qty) for r in records] == [("folder", 2), ("box", 3)]


def test_type_and_qty_used_when_counts_missing():
    records, _ = parse_rows(sheet(
        [1, datetime(2026, 2, 4), "IRIS 2", "JAINA FOAM", "", None, None,
         "Folder", 2, "", ""],
    ))
    assert [(r.type, r.qty, r.status) for r in records] == [
        ("folder", 2, "sent")
    ]
    assert records[0].location is None


@pytest.mark.parametrize("returned,expected,note", [
    (1, 1, None),
    ("Yes", 2, None),
    ("—", 0, None),
    ("damaged", 0, "Returned in sheet: damaged"),
])
def test_returned_column(returned, expected, note):
    records, _ = parse_rows(sheet(
        [1, datetime(2026, 2, 4), "IRIS 2", "X", "", 2, 0, "FOLDER", 2,
         returned, "RECEIVED"],
    ))
    assert records[0].returned_qty == expected
    assert records[0].notes == note


def test_unknown_status_is_kept_as_note():
    records, _ = parse_rows(sheet(
        [1, datetime(2026, 2, 4), "IRIS 2", "X", "", 1, 0, "FOLDER", 1, "",
         "ON HOLD"],
    ))
    assert records[0].status == "sent"
    assert records[0].notes == "Status in sheet: ON HOLD"


def test_bad_rows_are_reported_not_guessed():
    records, problems = parse_rows(sheet(
        [1, None, "IRIS 2", "X", "", 1, 0, "FOLDER", 1, "", ""],
        [2, datetime(2026, 2, 4), "IRIS 2", "X", "", 0, 0, "", 0, "", ""],
        [None] * 11,  # spacer row: silently ignored
    ))
    assert records == []
    assert len(problems) == 2
    assert problems[0].startswith("row 4:")


def test_missing_header_is_an_error():
    with pytest.raises(ValueError, match="header row"):
        parse_rows(pd.DataFrame([["a", "b"], [1, 2]], dtype=object))


def test_import_keys_number_identical_rows():
    row = [1, datetime(2025, 11, 22), "TREND PANEL NEW", "SARVAGYA", "",
           1, 0, "FOLDER", 1, "", "RECEIVED"]
    records, _ = parse_rows(sheet(row, row))
    keys = import_keys(records, "Distribution Log")
    assert len(set(keys)) == 2
    assert keys[0].endswith("|1") and keys[1].endswith("|2")
    # stable across runs
    assert keys == import_keys(records, "Distribution Log")


def test_not_dispatched_rows_are_queued_with_an_order_date():
    records, problems = parse_rows(sheet(
        [1, datetime(2026, 12, 7), "TREND LINER", "CHANDNI HARDWARE",
         "SAGAR", 1, 0, "FOLDER", 1, None, "NOT DISPATCHED"],
    ))
    assert problems == []
    (rec,) = records
    assert (rec.status, rec.sent_on, rec.ordered_on) == (
        "queued", None, date(2026, 12, 7)
    )
    assert import_keys(records, "S")[0].startswith("S|2026-12-07|")


def test_folder_sent_columns_and_tally_party():
    header = [
        "Date Sent", "Category Name", "Folder Sent", "Box Sent",
        "Retailer Name", "Location", "Status", "Tally Party",
    ]
    raw = pd.DataFrame([
        header,
        [datetime(2026, 1, 5), "ZURICH", 2, 1, "PLY PLANET", "INDORE",
         "RECEIVED", "PLY PLANET INDORE"],
        [datetime(2026, 1, 6), "ZURICH", 1, 0, "NEW SHOP", "DEWAS",
         "RECEIVED", None],
    ], dtype=object)
    records, problems = parse_rows(raw)
    assert problems == []
    assert [(r.type, r.qty, r.tally_party) for r in records] == [
        ("folder", 2, "PLY PLANET INDORE"),
        ("box", 1, "PLY PLANET INDORE"),
        ("folder", 1, None),
    ]
