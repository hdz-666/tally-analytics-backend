"""Quantities in an item's alternate unit (KG, Mtr…) instead of its main unit.

Tally keeps one main unit per item (here always Pcs) and, for a few items, an
alternate unit with a fixed conversion: mst_stock_item.conversion is how many
alternate units make one main unit ("HIND BOND 7 STAR (10KG)": 1 Pcs = 10 KG).
Voucher lines only carry the main-unit quantity, so the alternate quantity is
quantity × conversion.

Older items were set up in Tally without an alternate unit (HINDBOND 5KG
before HIND BOND 7 STAR (5KG)); public.item_unit_map gives them one, and
public.v_item_alt_unit merges both, so their old sales count too (setup.sql
Part 2B).

Every sales and purchase query takes an optional qty_unit. When given, the
query keeps only the items whose alternate unit it is — mixing KG and Mtr in
one total would be meaningless — and reports their quantity in that unit.
Amounts stay in rupees for the same rows.
"""

import asyncpg

# Each item's alternate unit and conversion: the mapping table, else Tally.
_UNITS = "public.v_item_alt_unit"

# Columns of the item-level materialized views, other than sold_qty.
_VIEW_COLUMNS = {
    "v_sales_monthly": ["month", "item", "stock_group", "sold_amount"],
    "v_sales_by_party": [
        "month", "party_name", "item", "stock_group", "sold_amount",
    ],
    "v_sales_by_area": [
        "month", "area", "pincode", "lat", "lon", "state", "resolution_level",
        "party_name", "item", "stock_group", "sold_amount",
    ],
}


def view_source(view: str, args: list, qty_unit: str | None) -> str:
    """FROM target for one of the item-level views: the view itself, or —
    with a qty_unit — only that unit's items, sold_qty converted. Keeps the
    view's column names, so the surrounding query needn't change. `view`
    may be schema-qualified; without a qty_unit it's returned as given."""
    if not qty_unit:
        return view
    args.append(qty_unit)
    cols = ", ".join(f"s.{c}" for c in _VIEW_COLUMNS[view.split(".")[-1]])
    return (
        f"(SELECT {cols}, s.sold_qty * u.conversion AS sold_qty"
        f" FROM {view} s"
        f" JOIN {_UNITS} u"
        f"   ON u.item = s.item AND u.alt_uom = ${len(args)}) AS src"
    )


def line_unit(args: list, qty_unit: str | None) -> tuple[str, str]:
    """For queries over voucher lines (trn_inventory as `i`): (extra AND
    clause keeping that unit's items, factor for quantities)."""
    if not qty_unit:
        return "", ""
    args.append(qty_unit)
    n = len(args)
    clause = (
        f"\n      AND i.item IN"
        f" (SELECT item FROM {_UNITS} WHERE alt_uom = ${n})"
    )
    factor = (
        f" * (SELECT u.conversion FROM {_UNITS} u"
        f" WHERE u.item = i.item AND u.alt_uom = ${n})"
    )
    return clause, factor


async def get_alt_units(
    conn: asyncpg.Connection, allowed_groups: list[str] | None = None
) -> list[dict]:
    """Alternate units in use and how many items have each, most first."""
    args: list = []
    scope = ""
    if allowed_groups is not None:
        args.append(allowed_groups)
        scope = " WHERE stock_group = ANY($1)"
    rows = await conn.fetch(
        f"""
        SELECT alt_uom AS uom, COUNT(*) AS items
        FROM {_UNITS}{scope}
        GROUP BY 1
        ORDER BY 2 DESC, 1
        """,
        *args,
    )
    return [dict(r) for r in rows]
