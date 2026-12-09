"""
Import the catalog Distribution Log spreadsheet into public.catalogs and
public.catalog_records (the Folder Order Book).

Re-runnable: each imported row gets an import_key, so running it again —
say after adding rows to the sheet — only loads rows it hasn't seen. Catalog
stock is not touched; imported catalogs start with stock untracked, and you
set real counts from Modify Catalog.

Expected columns (header row found automatically, case-insensitive):
    Date Sent, Category Name, Retailer Name, Location, Folder Sent,
    Box Sent, Type, Qty, Returned, Status, Tally Party
Only Date Sent, Category Name and Retailer Name are required. A row with
both folders and boxes becomes two records (one folder, one box). A row
whose status is "Not dispatched" goes to the dispatch queue, with the date
as the order date. Each retailer + location becomes a dealer; a Tally Party
value links a dealer that isn't linked yet to that Tally ledger.

Run from the backend root:
    .venv/Scripts/python.exe -m app.scripts.import_distribution_log PATH
        [--sheet "Distribution Log"] [--dry-run]
"""

import argparse
import asyncio
import math
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime

import asyncpg
import pandas as pd

from app.core.config import settings
from app.repositories import dealers_repo

COLUMNS = {
    "sent_on": ("date sent", "date"),
    "catalog": ("category name", "catalog", "catalogue", "category"),
    "retailer": ("retailer name", "retailer", "dealer", "dealer name"),
    "location": ("location", "city"),
    "folders": ("folders", "folder", "folder sent", "folders sent"),
    "boxes": ("boxes", "box", "box sent", "boxes sent"),
    "type": ("type",),
    "qty": ("qty", "quantity"),
    "returned": ("returned",),
    "status": ("status",),
    "tally_party": ("tally party", "tally name", "tally ledger"),
}
REQUIRED = ("sent_on", "catalog", "retailer")

STATUS_MAP = {
    "received": "received",
    "delivered": "received",
    "sent": "sent",
    "dispatched": "sent",
    "in transit": "sent",
    "pending": "sent",
    "returned": "returned",
    "not dispatched": "queued",
    "queued": "queued",
}
BLANKS = {"", "-", "—", "–", "nan", "none", "na", "n/a"}


@dataclass
class ParsedRecord:
    row: int  # spreadsheet row number, for messages
    sent_on: date | None  # None while queued
    catalog: str
    retailer: str
    location: str | None
    type: str
    qty: int
    returned_qty: int
    status: str
    notes: str | None
    ordered_on: date | None = None  # queued orders: when it was ordered
    tally_party: str | None = None


def _text(value) -> str:
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return ""
    return str(value).strip()


def _number(value) -> int | None:
    text = _text(value)
    if text.lower() in BLANKS:
        return 0
    try:
        return int(float(text))
    except ValueError:
        return None


def _date(value) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = _text(value)
    if not text:
        return None
    try:
        # Sheets in India are day-first (02-12-2025 is 2 Dec).
        return pd.to_datetime(text, dayfirst=True).date()
    except (ValueError, TypeError):
        return None


def find_header(raw: pd.DataFrame) -> int:
    """Index of the first row that names the required columns — the sheet
    may have a title block above the table."""
    for i in range(min(len(raw), 30)):
        cells = {_text(v).lower() for v in raw.iloc[i]}
        if all(any(a in cells for a in COLUMNS[k]) for k in REQUIRED):
            return i
    raise ValueError(
        "Couldn't find a header row with Date Sent, Category Name and "
        "Retailer Name"
    )


def map_columns(headers: list[str]) -> dict[str, int]:
    lowered = [_text(h).lower() for h in headers]
    mapping = {}
    for key, aliases in COLUMNS.items():
        for alias in aliases:
            if alias in lowered:
                mapping[key] = lowered.index(alias)
                break
    return mapping


def parse_rows(raw: pd.DataFrame) -> tuple[list[ParsedRecord], list[str]]:
    """Turn the sheet into records. Returns (records, problems); rows that
    can't be read are reported, not guessed."""
    header = find_header(raw)
    cols = map_columns(list(raw.iloc[header]))
    records: list[ParsedRecord] = []
    problems: list[str] = []

    def cell(r, key):
        return raw.iat[r, cols[key]] if key in cols else None

    for r in range(header + 1, len(raw)):
        row_no = r + 1
        catalog = _text(cell(r, "catalog"))
        retailer = _text(cell(r, "retailer"))
        if not catalog and not retailer:
            continue  # blank / spacer row
        sent_on = _date(cell(r, "sent_on"))
        if not (catalog and retailer and sent_on):
            problems.append(
                f"row {row_no}: missing date, catalog or retailer — skipped"
            )
            continue

        notes = []
        status_raw = _text(cell(r, "status"))
        status = STATUS_MAP.get(status_raw.lower(), "sent")
        if status_raw and status_raw.lower() not in STATUS_MAP:
            notes.append(f"Status in sheet: {status_raw}")

        folders = _number(cell(r, "folders"))
        boxes = _number(cell(r, "boxes"))
        qty = _number(cell(r, "qty"))
        type_raw = _text(cell(r, "type")).lower()

        # Folder/box split: the count columns win; else Type + Qty.
        parts = [
            (t, n) for t, n in (("folder", folders), ("box", boxes)) if n
        ]
        if not parts and type_raw in ("folder", "box") and qty:
            parts = [(type_raw, qty)]
        if not parts:
            problems.append(
                f"row {row_no}: no folder/box quantity — skipped"
            )
            continue

        returned_raw = _text(cell(r, "returned"))
        returned = _number(cell(r, "returned"))
        if returned is None:
            # Not a number: "Yes" means all of it; anything else is kept
            # as a note rather than guessed.
            if returned_raw.lower() in ("yes", "y", "true", "returned"):
                returned = -1
            else:
                notes.append(f"Returned in sheet: {returned_raw}")
                returned = 0

        queued = status == "queued"
        for type_, n in parts:
            records.append(ParsedRecord(
                row=row_no,
                sent_on=None if queued else sent_on,
                ordered_on=sent_on if queued else None,
                tally_party=_text(cell(r, "tally_party")) or None,
                catalog=catalog,
                retailer=retailer,
                location=_text(cell(r, "location")) or None,
                type=type_,
                qty=n,
                returned_qty=n if returned == -1 else min(returned, n),
                status=status,
                notes="; ".join(notes) or None,
            ))
    return records, problems


def import_keys(records: list[ParsedRecord], sheet: str) -> list[str]:
    """Stable per-row keys. Identical rows are legitimate (the same catalog
    sent twice on one day), so repeats are numbered."""
    seen: Counter = Counter()
    keys = []
    for rec in records:
        base = (
            f"{sheet}|{rec.sent_on or rec.ordered_on}|{rec.catalog.upper()}|"
            f"{rec.retailer.upper()}|{rec.type}|{rec.qty}"
        )
        seen[base] += 1
        keys.append(f"{base}|{seen[base]}")
    return keys


async def load(
    records: list[ParsedRecord], keys: list[str]
) -> tuple[int, int]:
    conn = await asyncpg.connect(settings.database_url, statement_cache_size=0)
    try:
        async with conn.transaction():
            names = sorted({r.catalog for r in records}, key=str.upper)
            created = await conn.fetch(
                """
                INSERT INTO public.catalogs (name)
                SELECT unnest($1::text[])
                ON CONFLICT ((upper(name))) DO NOTHING
                RETURNING id
                """,
                names,
            )
            ids = {
                row["key"]: row["id"]
                for row in await conn.fetch(
                    "SELECT upper(name) AS key, id FROM public.catalogs"
                )
            }
            inserted = 0
            for rec, key in zip(records, keys):
                dealer_id = await dealers_repo.ensure_dealer(
                    conn, rec.retailer, rec.location, rec.tally_party
                )
                result = await conn.execute(
                    """
                    INSERT INTO public.catalog_records
                        (sent_on, ordered_on, catalog_id, retailer, location,
                         type, qty, returned_qty, status, notes, import_key,
                         dealer_id)
                    VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11,
                            $12)
                    ON CONFLICT (import_key) DO NOTHING
                    """,
                    rec.sent_on, rec.ordered_on, ids[rec.catalog.upper()],
                    rec.retailer, rec.location, rec.type, rec.qty,
                    rec.returned_qty, rec.status, rec.notes, key, dealer_id,
                )
                inserted += result == "INSERT 0 1"
        return len(created), inserted
    finally:
        await conn.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("path", help="the .xlsx (or .csv) file")
    parser.add_argument("--sheet", default="Distribution Log")
    parser.add_argument(
        "--dry-run", action="store_true",
        help="parse and report, write nothing",
    )
    args = parser.parse_args()

    if args.path.lower().endswith(".csv"):
        raw = pd.read_csv(args.path, header=None, dtype=object)
    else:
        raw = pd.read_excel(
            args.path, sheet_name=args.sheet, header=None, dtype=object
        )
    records, problems = parse_rows(raw)
    keys = import_keys(records, args.sheet)

    dealers = {
        (r.retailer.upper(), (r.location or "").upper()) for r in records
    }
    print(f"Parsed {len(records)} records "
          f"({len({r.catalog.upper() for r in records})} catalogs, "
          f"{len(dealers)} dealers, "
          f"{sum(r.status == 'queued' for r in records)} queued)")
    for p in problems:
        print("  !", p)
    if args.dry_run:
        print("Dry run — nothing written.")
        return

    catalogs, inserted = asyncio.run(load(records, keys))
    print(f"Created {catalogs} catalogs, inserted {inserted} records "
          f"({len(records) - inserted} already imported).")


if __name__ == "__main__":
    main()
