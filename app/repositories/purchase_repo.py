"""Company A purchases, read live from the vouchers (no view to refresh).

Amounts are the item lines' taxable value — GST and other ledger lines on
the voucher are not included. Debit notes (purchase returns) are excluded.
"""
from datetime import date

import asyncpg

from app.repositories.qty_units import line_unit
from app.repositories.sales_repo import line_filters
from app.schemas.purchases import (
    ItemPurchaseSchema,
    PurchaseGroupSchema,
    SupplierPurchaseSchema,
)

_PURCHASE_LINES = """
    FROM tallydb.trn_voucher v
    JOIN tallydb.trn_inventory i        ON i.guid = v.guid
    LEFT JOIN tallydb.mst_stock_item si ON si.name = i.item
    WHERE v.voucher_type IN (
            SELECT name FROM tallydb.mst_vouchertype WHERE parent = 'Purchase'
        )
      AND i.quantity > 0
"""


async def get_by_group(
    conn: asyncpg.Connection,
    from_date: date | None = None,
    to_date: date | None = None,
    stock_groups: list[str] | None = None,
    qty_unit: str | None = None,
) -> list[PurchaseGroupSchema]:
    args: list = []
    filters = line_filters(args, from_date, to_date, stock_groups, None)
    unit_filter, factor = line_unit(args, qty_unit)
    rows = await conn.fetch(
        f"""
        SELECT DATE_TRUNC('month', v.date)::date AS month,
               COALESCE(NULLIF(si.parent, ''), 'Uncategorised')
                                                 AS stock_group,
               SUM(i.quantity{factor})           AS purchased_qty,
               SUM(ABS(i.amount))                AS purchased_amount
        {_PURCHASE_LINES}{filters}{unit_filter}
        GROUP BY 1, 2
        ORDER BY 2, 1
        """,
        *args,
    )
    return [PurchaseGroupSchema(**dict(r)) for r in rows]


async def get_suppliers(
    conn: asyncpg.Connection,
    from_date: date | None = None,
    to_date: date | None = None,
    stock_groups: list[str] | None = None,
    qty_unit: str | None = None,
) -> list[SupplierPurchaseSchema]:
    args: list = []
    filters = line_filters(args, from_date, to_date, stock_groups, None)
    unit_filter, factor = line_unit(args, qty_unit)
    rows = await conn.fetch(
        f"""
        SELECT COALESCE(NULLIF(v.party_name, ''), '(No party)') AS party_name,
               SUM(ABS(i.amount))     AS purchased_amount,
               SUM(i.quantity{factor}) AS purchased_qty,
               COUNT(DISTINCT i.item) AS item_count,
               COUNT(DISTINCT v.guid) AS invoice_count,
               MAX(v.date)            AS last_purchase
        {_PURCHASE_LINES}{filters}{unit_filter}
        GROUP BY 1
        ORDER BY purchased_amount DESC
        """,
        *args,
    )
    return [SupplierPurchaseSchema(**dict(r)) for r in rows]


async def get_items(
    conn: asyncpg.Connection,
    from_date: date | None = None,
    to_date: date | None = None,
    stock_groups: list[str] | None = None,
    qty_unit: str | None = None,
) -> list[ItemPurchaseSchema]:
    args: list = []
    filters = line_filters(args, from_date, to_date, stock_groups, None)
    unit_filter, factor = line_unit(args, qty_unit)
    rows = await conn.fetch(
        f"""
        SELECT i.item,
               NULLIF(si.parent, '')  AS stock_group,
               SUM(i.quantity{factor}) AS purchased_qty,
               SUM(ABS(i.amount))     AS purchased_amount,
               SUM(ABS(i.amount))
                 / NULLIF(SUM(i.quantity{factor}), 0) AS avg_rate,
               COUNT(DISTINCT v.guid) AS invoice_count,
               MAX(v.date)            AS last_purchase
        {_PURCHASE_LINES}{filters}{unit_filter}
        GROUP BY i.item, si.parent
        ORDER BY purchased_amount DESC
        """,
        *args,
    )
    return [ItemPurchaseSchema(**dict(r)) for r in rows]
