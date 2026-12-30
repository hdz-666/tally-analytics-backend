import asyncpg
from datetime import date
from app.repositories.qty_units import line_unit, view_source
from app.schemas.sales import (
    MonthlySalesSchema,
    GroupSalesSchema,
    LedgerInvoiceLineSchema,
    LedgerSalesSchema,
    TopMoverSchema,
)


def _scope(
    conditions: list[str], args: list, allowed_groups: list[str] | None
) -> None:
    """Restrict to a company exec's stock groups; None means unrestricted."""
    if allowed_groups is not None:
        args.append(allowed_groups)
        conditions.append(f"stock_group = ANY(${len(args)})")


def _party(conditions: list[str], args: list, party: str | None) -> None:
    if party:
        args.append(party)
        conditions.append(f"party_name = ${len(args)}")


async def get_monthly_sales(
    conn: asyncpg.Connection,
    item: str | None = None,
    from_date: date | None = None,
    to_date: date | None = None,
    allowed_groups: list[str] | None = None,
    party: str | None = None,
    qty_unit: str | None = None,
) -> list[MonthlySalesSchema]:
    conditions = []
    args: list = []

    if item:
        args.append(item)
        conditions.append(f"item = ${len(args)}")
    if from_date:
        args.append(from_date)
        conditions.append(f"month >= ${len(args)}")
    if to_date:
        args.append(to_date)
        conditions.append(f"month <= ${len(args)}")
    _scope(conditions, args, allowed_groups)
    _party(conditions, args, party)

    where = ("WHERE " + " AND ".join(conditions)) if conditions else ""
    # A ledger filter needs the per-party view, summed back to item level.
    view = view_source(
        "v_sales_by_party" if party else "v_sales_monthly", args, qty_unit
    )
    source = (
        f"""SELECT month, item, stock_group,
                   SUM(sold_qty) AS sold_qty, SUM(sold_amount) AS sold_amount
            FROM {view} {where}
            GROUP BY month, item, stock_group"""
        if party
        else f"SELECT * FROM {view} {where}"
    )
    rows = await conn.fetch(f"{source} ORDER BY item, month", *args)
    return [MonthlySalesSchema(**dict(r)) for r in rows]


async def get_sales_by_group(
    conn: asyncpg.Connection,
    from_date: date | None = None,
    to_date: date | None = None,
    allowed_groups: list[str] | None = None,
    party: str | None = None,
    qty_unit: str | None = None,
) -> list[GroupSalesSchema]:
    conditions = []
    args: list = []

    if from_date:
        args.append(from_date)
        conditions.append(f"month >= ${len(args)}")
    if to_date:
        args.append(to_date)
        conditions.append(f"month <= ${len(args)}")
    _scope(conditions, args, allowed_groups)
    _party(conditions, args, party)

    where = ("WHERE " + " AND ".join(conditions)) if conditions else ""
    # The by-group view has no item, so a qty_unit needs an item-level view.
    if party or qty_unit:
        view = view_source(
            "v_sales_by_party" if party else "v_sales_monthly", args, qty_unit
        )
        source = f"""SELECT month,
                   COALESCE(stock_group, 'Uncategorised') AS stock_group,
                   SUM(sold_qty) AS sold_qty, SUM(sold_amount) AS sold_amount
            FROM {view} {where}
            GROUP BY 1, 2"""
    else:
        source = f"SELECT * FROM v_sales_by_group {where}"
    rows = await conn.fetch(f"{source} ORDER BY stock_group, month", *args)
    return [GroupSalesSchema(**dict(r)) for r in rows]


async def get_top_movers(
    conn: asyncpg.Connection,
    limit: int = 20,
    from_date: date | None = None,
    to_date: date | None = None,
    stock_group: str | None = None,
    allowed_groups: list[str] | None = None,
    qty_unit: str | None = None,
) -> list[TopMoverSchema]:
    # v_top_moving_items is unfiltered, so any filter needs the live query.
    filtered = from_date or to_date or stock_group or qty_unit
    if filtered or allowed_groups is not None:
        conditions: list[str] = []
        args: list = [limit]
        if from_date:
            args.append(from_date)
            conditions.append(f"month >= ${len(args)}")
        if to_date:
            args.append(to_date)
            conditions.append(f"month <= ${len(args)}")
        if stock_group:
            args.append(stock_group)
            conditions.append(f"stock_group = ${len(args)}")
        _scope(conditions, args, allowed_groups)
        where = ("WHERE " + " AND ".join(conditions)) if conditions else ""
        view = view_source("v_sales_monthly", args, qty_unit)
        rows = await conn.fetch(
            f"""
            SELECT item, stock_group,
                   SUM(sold_qty)         AS total_qty,
                   SUM(sold_amount)      AS total_amount,
                   COUNT(DISTINCT month) AS months_active
            FROM {view}
            {where}
            GROUP BY item, stock_group
            ORDER BY total_amount DESC
            LIMIT $1
            """,
            *args,
        )
    else:
        rows = await conn.fetch(
            "SELECT * FROM v_top_moving_items"
            " ORDER BY total_amount DESC LIMIT $1",
            limit
        )
    return [TopMoverSchema(**dict(r)) for r in rows]


_SALES_LINES = """
    FROM tallydb.trn_voucher v
    JOIN tallydb.trn_inventory i        ON i.guid = v.guid
    LEFT JOIN tallydb.mst_stock_item si ON si.name = i.item
    WHERE v.voucher_type IN (
            SELECT name FROM tallydb.mst_vouchertype WHERE parent = 'Sales'
        )
      AND i.quantity < 0
      AND COALESCE(v.party_name, '') <> ''
"""


def line_filters(
    args: list,
    from_date: date | None,
    to_date: date | None,
    stock_groups: list[str] | None,
    allowed_groups: list[str] | None,
) -> str:
    """Extra AND clauses for the sales-line queries below. stock_groups is
    the user's category filter; allowed_groups a company exec's scope."""
    clauses = []
    if from_date:
        args.append(from_date)
        clauses.append(f"v.date >= ${len(args)}")
    if to_date:
        args.append(to_date)
        clauses.append(f"v.date <= ${len(args)}")
    for groups in (stock_groups, allowed_groups):
        if groups is not None:
            args.append(groups)
            clauses.append(f"si.parent = ANY(${len(args)})")
    return "".join(f"\n      AND {c}" for c in clauses)


async def get_ledger_sales(
    conn: asyncpg.Connection,
    from_date: date | None = None,
    to_date: date | None = None,
    stock_groups: list[str] | None = None,
    allowed_groups: list[str] | None = None,
    qty_unit: str | None = None,
) -> list[LedgerSalesSchema]:
    """Sales per ledger (party) — read from the vouchers, not the monthly
    views, so invoice counts and the last sale date are exact."""
    args: list = []
    filters = line_filters(
        args, from_date, to_date, stock_groups, allowed_groups
    )
    unit_filter, factor = line_unit(args, qty_unit)
    rows = await conn.fetch(
        f"""
        SELECT v.party_name,
               SUM(ABS(i.amount))     AS sold_amount,
               SUM(ABS(i.quantity){factor}) AS sold_qty,
               COUNT(DISTINCT i.item) AS item_count,
               COUNT(DISTINCT v.guid) AS invoice_count,
               MAX(v.date)            AS last_sale
        {_SALES_LINES}{filters}{unit_filter}
        GROUP BY v.party_name
        ORDER BY sold_amount DESC
        """,
        *args,
    )
    return [LedgerSalesSchema(**dict(r)) for r in rows]


async def get_ledger_invoices(
    conn: asyncpg.Connection,
    party: str,
    from_date: date | None = None,
    to_date: date | None = None,
    stock_groups: list[str] | None = None,
    allowed_groups: list[str] | None = None,
    qty_unit: str | None = None,
) -> list[LedgerInvoiceLineSchema]:
    """One ledger's sales lines, newest first, with their voucher."""
    args: list = [party]
    filters = line_filters(
        args, from_date, to_date, stock_groups, allowed_groups
    )
    unit_filter, factor = line_unit(args, qty_unit)
    rows = await conn.fetch(
        f"""
        SELECT v.guid           AS voucher_id,
               v.date           AS sold_on,
               v.voucher_number,
               v.voucher_type,
               i.item,
               si.parent        AS stock_group,
               ABS(i.quantity){factor} AS qty,
               ABS(i.amount)    AS amount
        {_SALES_LINES}
      AND v.party_name = $1{filters}{unit_filter}
        ORDER BY v.date DESC, v.voucher_number DESC, i.item
        """,
        *args,
    )
    return [LedgerInvoiceLineSchema(**dict(r)) for r in rows]
