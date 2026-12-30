"""Folder Sales Analysis: net sales per party and stock group, next to the
folders and boxes each retailer has been sent. Reads the vouchers live
(no materialized view), so it's current right after a Tally sync."""

from datetime import date

import asyncpg

from app.repositories.qty_units import line_unit
from app.schemas.folder_analysis import (
    CASH_PARTY,
    FolderSendsSchema,
    PartyGroupSalesSchema,
    RateDiffSchema,
)

# Cash sales are booked to a ledger called CASH; a blank party is walk-in too.
_PARTY = f"""
    CASE WHEN UPPER(TRIM(COALESCE(v.party_name, ''))) IN ('', 'CASH')
         THEN '{CASH_PARTY}' ELSE v.party_name END"""


def _sum(expr: str, where: str) -> str:
    return f"COALESCE(SUM({expr}) FILTER (WHERE {where}), 0)"


def _date_filters(args: list, from_date: date | None, to_date: date | None) -> str:
    clauses = []
    if from_date:
        args.append(from_date)
        clauses.append(f"v.date >= ${len(args)}")
    if to_date:
        args.append(to_date)
        clauses.append(f"v.date <= ${len(args)}")
    return "".join(f"\n      AND {c}" for c in clauses)


async def get_party_group_sales(
    conn: asyncpg.Connection,
    from_date: date | None = None,
    to_date: date | None = None,
    qty_unit: str | None = None,
) -> list[PartyGroupSalesSchema]:
    """Sales minus credit notes, per party and the item's stock group.

    Tally stores sales lines with a negative quantity and positive amount,
    and credit-note (return) lines the other way round: positive quantity,
    negative amount. ABS() on both and a subtraction gives net sales.
    Amounts are the pre-tax taxable value, like every other sales page.
    Quantities net the same way, in the main unit or the given qty_unit.
    """
    args: list = []
    filters = _date_filters(args, from_date, to_date)
    unit_filter, factor = line_unit(args, qty_unit)
    is_sale = "vt.parent = 'Sales' AND i.quantity < 0"
    is_return = "vt.parent = 'Credit Note'"
    amount, qty = "ABS(i.amount)", f"ABS(i.quantity){factor}"
    rows = await conn.fetch(
        f"""
        SELECT {_PARTY}                AS party_name,
               NULLIF(si.parent, '')   AS stock_group,
               {_sum(amount, is_sale)}    AS sales,
               {_sum(amount, is_return)}  AS returns,
               {_sum(qty, is_sale)}       AS sales_qty,
               {_sum(qty, is_return)}     AS returns_qty
        FROM tallydb.trn_voucher v
        JOIN tallydb.mst_vouchertype vt
          ON vt.name = v.voucher_type AND vt.parent IN ('Sales', 'Credit Note')
        JOIN tallydb.trn_inventory i        ON i.guid = v.guid
        LEFT JOIN tallydb.mst_stock_item si ON si.name = i.item
        WHERE TRUE{filters}{unit_filter}
        GROUP BY 1, 2
        """,
        *args,
    )
    return [
        PartyGroupSalesSchema(
            party_name=r["party_name"],
            stock_group=r["stock_group"],
            sales=r["sales"],
            returns=r["returns"],
            net_sales=r["sales"] - r["returns"],
            net_qty=r["sales_qty"] - r["returns_qty"],
        )
        for r in rows
    ]


async def get_rate_diffs(
    conn: asyncpg.Connection,
    from_date: date | None = None,
    to_date: date | None = None,
) -> list[RateDiffSchema]:
    """Credit notes with no item lines — rate differences and similar. Their
    pre-tax value is the Sales Accounts line (GST and round-off excluded)."""
    args: list = []
    filters = _date_filters(args, from_date, to_date)
    rows = await conn.fetch(
        f"""
        SELECT {_PARTY}            AS party_name,
               SUM(ABS(a.amount))  AS amount
        FROM tallydb.trn_voucher v
        JOIN tallydb.mst_vouchertype vt
          ON vt.name = v.voucher_type AND vt.parent = 'Credit Note'
        JOIN tallydb.trn_accounting a ON a.guid = v.guid
        JOIN tallydb.mst_ledger l     ON l.name = a.ledger AND l.parent = 'Sales Accounts'
        WHERE NOT EXISTS (
                SELECT 1 FROM tallydb.trn_inventory i WHERE i.guid = v.guid
              ){filters}
        GROUP BY 1
        """,
        *args,
    )
    return [RateDiffSchema(**dict(r)) for r in rows]


async def get_folder_sends(conn: asyncpg.Connection) -> list[FolderSendsSchema]:
    """All-time folders and boxes sent, per dealer and catalog.
    Orders still in the dispatch queue haven't been sent, so they're left out."""
    rows = await conn.fetch(
        """
        SELECT r.dealer_id,
               c.name           AS catalog_name,
               c.stock_group,
               COALESCE(SUM(r.qty) FILTER (WHERE r.type = 'folder'), 0) AS folders,
               COALESCE(SUM(r.qty) FILTER (WHERE r.type = 'box'), 0)    AS boxes,
               MIN(r.sent_on)   AS first_sent,
               MAX(r.sent_on)   AS last_sent
        FROM public.catalog_records r
        JOIN public.catalogs c ON c.id = r.catalog_id
        WHERE r.status <> 'queued' AND r.dealer_id IS NOT NULL
        GROUP BY 1, 2, 3
        """
    )
    return [FolderSendsSchema(**dict(r)) for r in rows]


# Customer ledgers: every party with a sales voucher, plus Sundry Debtors
# ledgers with none yet — a dealer can be linked as soon as the ledger exists.
_PARTIES = """
    SELECT v.party_name AS name
    FROM tallydb.trn_voucher v
    WHERE v.voucher_type IN (
            SELECT name FROM tallydb.mst_vouchertype WHERE parent = 'Sales'
          )
    UNION
    SELECT l.name
    FROM tallydb.mst_ledger l
    JOIN tallydb.mst_group g ON g.name = l.parent
    WHERE g.primary_group = 'Sundry Debtors'
"""


async def get_parties(conn: asyncpg.Connection) -> list[str]:
    """Tally ledgers a dealer can be linked to (cash excluded)."""
    rows = await conn.fetch(
        f"""
        SELECT name FROM ({_PARTIES}) p
        WHERE UPPER(TRIM(COALESCE(name, ''))) NOT IN ('', 'CASH')
        ORDER BY 1
        """
    )
    return [r["name"] for r in rows]


async def is_party(conn: asyncpg.Connection, party: str) -> bool:
    return bool(
        await conn.fetchval(
            f"SELECT EXISTS (SELECT 1 FROM ({_PARTIES}) p WHERE name = $1)",
            party,
        )
    )
