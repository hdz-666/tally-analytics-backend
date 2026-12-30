"""Quantities in an item's alternate unit (KG, Mtr…) instead of its main unit.

Tally keeps one main unit per item (here always Pcs) and, for a few items, an
alternate unit with a fixed conversion: mst_stock_item.conversion is how many
alternate units make one main unit ("HIND BOND 7 STAR (10KG)": 1 Pcs = 10 KG).
Voucher lines only carry the main-unit quantity, so the alternate quantity is
quantity × conversion.

Every sales and purchase query takes an optional qty_unit. When given, the
query keeps only the items whose alternate unit it is — mixing KG and Mtr in
one total would be meaningless — and reports their quantity in that unit.
Amounts stay in rupees for the same rows.
"""

import asyncpg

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
        f" JOIN tallydb.mst_stock_item u"
        f"   ON u.name = s.item AND u.alternate_uom = ${len(args)}) AS src"
    )


def line_unit(args: list, qty_unit: str | None) -> tuple[str, str]:
    """For queries over voucher lines that join mst_stock_item as `si`:
    (extra AND clause keeping that unit's items, factor for quantities)."""
    if not qty_unit:
        return "", ""
    args.append(qty_unit)
    clause = f"\n      AND si.alternate_uom = ${len(args)}"
    return clause, " * si.conversion"


async def get_alt_units(
    conn: asyncpg.Connection, allowed_groups: list[str] | None = None
) -> list[dict]:
    """Alternate units in use and how many items have each, most first."""
    args: list = []
    scope = ""
    if allowed_groups is not None:
        args.append(allowed_groups)
        scope = " AND parent = ANY($1)"
    rows = await conn.fetch(
        f"""
        SELECT alternate_uom AS uom, COUNT(*) AS items
        FROM tallydb.mst_stock_item
        WHERE NULLIF(alternate_uom, '') IS NOT NULL
          AND COALESCE(conversion, 0) > 0{scope}
        GROUP BY 1
        ORDER BY 2 DESC, 1
        """,
        *args,
    )
    return [dict(r) for r in rows]
