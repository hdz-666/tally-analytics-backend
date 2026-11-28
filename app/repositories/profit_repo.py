"""Gross profit: sales lines, Tally costs and the settings tables (Part 4B
of sql/setup.sql, plus manual_costs / loan_config from Part 4)."""
from datetime import date

import asyncpg

from app.repositories.sales_repo import line_filters
from app.schemas.profit import (
    CostPriceIn,
    CostPriceSchema,
    DirectCostIn,
    DirectCostSchema,
    LoanIn,
    LoanSchema,
    OverheadIn,
    OverheadSchema,
    OverheadUpdate,
    PctCostIn,
    PctCostSchema,
)
from app.services.profit import SalesLine, month_starts, monthly_interest


# ── report inputs ────────────────────────────────────────────────────────────

async def get_sales_lines(
    conn: asyncpg.Connection,
    from_date: date | None,
    to_date: date | None,
    stock_groups: list[str] | None,
) -> list[SalesLine]:
    """Sales per item per month — same rules as the Sales page (sales
    vouchers, stock going out, taxable value)."""
    args: list = []
    filters = line_filters(args, from_date, to_date, stock_groups, None)
    rows = await conn.fetch(
        f"""
        SELECT DATE_TRUNC('month', v.date)::date AS month,
               i.item,
               si.parent          AS stock_group,
               SUM(ABS(i.quantity)) AS qty,
               SUM(ABS(i.amount))   AS amount
        FROM tallydb.trn_voucher v
        JOIN tallydb.trn_inventory i        ON i.guid = v.guid
        LEFT JOIN tallydb.mst_stock_item si ON si.name = i.item
        WHERE v.voucher_type IN (
                SELECT name FROM tallydb.mst_vouchertype WHERE parent = 'Sales'
            )
          AND i.quantity < 0{filters}
        GROUP BY 1, 2, 3
        """,
        *args,
    )
    return [
        SalesLine(
            month=r["month"],
            item=r["item"],
            stock_group=r["stock_group"] or None,
            qty=float(r["qty"]),
            amount=float(r["amount"]),
        )
        for r in rows
    ]


async def get_tally_unit_costs(
    conn: asyncpg.Connection, items: list[str]
) -> dict[str, float]:
    """Weighted average cost: opening stock plus every purchase."""
    if not items:
        return {}
    rows = await conn.fetch(
        """
        WITH p AS (
            SELECT i.item,
                   SUM(i.quantity)    AS qty,
                   SUM(ABS(i.amount)) AS amount
            FROM tallydb.trn_voucher v
            JOIN tallydb.trn_inventory i ON i.guid = v.guid
            WHERE v.voucher_type IN (
                    SELECT name FROM tallydb.mst_vouchertype
                    WHERE parent = 'Purchase'
                )
              AND i.quantity > 0
              AND i.item = ANY($1)
            GROUP BY i.item
        ),
        o AS (
            SELECT name,
                   CASE WHEN opening_balance > 0
                        THEN opening_balance ELSE 0 END AS qty,
                   CASE WHEN opening_balance > 0
                        THEN ABS(COALESCE(opening_value, 0))
                        ELSE 0 END                     AS amount
            FROM tallydb.mst_stock_item
            WHERE name = ANY($1)
        )
        SELECT o.name AS item,
               (o.amount + COALESCE(p.amount, 0))
                 / NULLIF(o.qty + COALESCE(p.qty, 0), 0) AS unit_cost
        FROM o
        LEFT JOIN p ON p.item = o.name
        """,
        items,
    )
    return {
        r["item"]: float(r["unit_cost"])
        for r in rows
        if r["unit_cost"] is not None
    }


async def get_group_parents(conn: asyncpg.Connection) -> dict[str, str | None]:
    rows = await conn.fetch("SELECT name, parent FROM tallydb.mst_stock_group")
    return {r["name"]: r["parent"] for r in rows}


# ── loans ────────────────────────────────────────────────────────────────────

_LOAN_COLS = """id, loan_name, principal,
       COALESCE(annual_rate_pct, monthly_rate_pct * 12) AS annual_rate_pct,
       start_date, end_date, notes"""


def _loan(row) -> LoanSchema:
    d = dict(row)
    d["principal"] = float(d["principal"])
    d["annual_rate_pct"] = float(d["annual_rate_pct"])
    return LoanSchema(**d, monthly_interest=round(monthly_interest(d), 2))


async def list_loans(conn: asyncpg.Connection) -> list[LoanSchema]:
    rows = await conn.fetch(
        f"SELECT {_LOAN_COLS} FROM tallypnl.loan_config"
        " ORDER BY start_date, id"
    )
    return [_loan(r) for r in rows]


def _loan_args(body: LoanIn) -> list:
    return [
        body.loan_name,
        body.principal,
        body.annual_rate_pct / 12,  # the P&L view reads the monthly rate
        body.annual_rate_pct,
        body.start_date,
        body.end_date,
        body.notes,
    ]


async def create_loan(conn: asyncpg.Connection, body: LoanIn) -> LoanSchema:
    row = await conn.fetchrow(
        f"""
        INSERT INTO tallypnl.loan_config
            (loan_name, principal, monthly_rate_pct, annual_rate_pct,
             start_date, end_date, notes)
        VALUES ($1, $2, $3, $4, $5, $6, $7)
        RETURNING {_LOAN_COLS}
        """,
        *_loan_args(body),
    )
    return _loan(row)


async def update_loan(
    conn: asyncpg.Connection, loan_id: int, body: LoanIn
) -> LoanSchema | None:
    row = await conn.fetchrow(
        f"""
        UPDATE tallypnl.loan_config
        SET loan_name = $2, principal = $3, monthly_rate_pct = $4,
            annual_rate_pct = $5, start_date = $6, end_date = $7, notes = $8
        WHERE id = $1
        RETURNING {_LOAN_COLS}
        """,
        loan_id,
        *_loan_args(body),
    )
    return _loan(row) if row else None


async def delete_loan(conn: asyncpg.Connection, loan_id: int) -> bool:
    return bool(
        await conn.fetchval(
            "DELETE FROM tallypnl.loan_config WHERE id = $1 RETURNING id",
            loan_id,
        )
    )


# ── overheads (manual_costs) ─────────────────────────────────────────────────

_OVERHEAD_COLS = "id, period AS month, cost_type, amount, notes"


def _overhead(row) -> OverheadSchema:
    d = dict(row)
    d["amount"] = float(d["amount"])
    return OverheadSchema(**d)


async def list_overheads(
    conn: asyncpg.Connection,
    from_date: date | None = None,
    to_date: date | None = None,
) -> list[OverheadSchema]:
    conditions, args = [], []
    if from_date:
        args.append(from_date.replace(day=1))
        conditions.append(f"period >= ${len(args)}")
    if to_date:
        args.append(to_date)
        conditions.append(f"period <= ${len(args)}")
    where = ("WHERE " + " AND ".join(conditions)) if conditions else ""
    rows = await conn.fetch(
        f"SELECT {_OVERHEAD_COLS} FROM tallypnl.manual_costs {where}"
        " ORDER BY period, cost_type",
        *args,
    )
    return [_overhead(r) for r in rows]


async def add_overheads(
    conn: asyncpg.Connection, body: OverheadIn
) -> list[OverheadSchema]:
    months = month_starts(body.from_month, body.to_month or body.from_month)
    out = []
    async with conn.transaction():
        for m in months:
            row = await conn.fetchrow(
                f"""
                INSERT INTO tallypnl.manual_costs
                    (period, cost_type, amount, notes)
                VALUES ($1, $2, $3, $4)
                ON CONFLICT (period, cost_type)
                DO UPDATE SET amount = EXCLUDED.amount, notes = EXCLUDED.notes
                RETURNING {_OVERHEAD_COLS}
                """,
                m,
                body.cost_type,
                body.amount,
                body.notes,
            )
            out.append(_overhead(row))
    return out


async def update_overhead(
    conn: asyncpg.Connection, overhead_id: int, body: OverheadUpdate
) -> OverheadSchema | None:
    row = await conn.fetchrow(
        f"""
        UPDATE tallypnl.manual_costs
        SET cost_type = $2, amount = $3, notes = $4
        WHERE id = $1
        RETURNING {_OVERHEAD_COLS}
        """,
        overhead_id,
        body.cost_type,
        body.amount,
        body.notes,
    )
    return _overhead(row) if row else None


async def delete_overhead(conn: asyncpg.Connection, overhead_id: int) -> bool:
    return bool(
        await conn.fetchval(
            "DELETE FROM tallypnl.manual_costs WHERE id = $1 RETURNING id",
            overhead_id,
        )
    )


# ── cost prices ──────────────────────────────────────────────────────────────

_COST_COLS = "id, item, stock_group, basis, value, notes"


def _cost_price(row) -> CostPriceSchema:
    d = dict(row)
    d["value"] = float(d["value"])
    return CostPriceSchema(**d)


async def list_cost_prices(
    conn: asyncpg.Connection,
) -> list[CostPriceSchema]:
    rows = await conn.fetch(
        f"SELECT {_COST_COLS} FROM tallypnl.cost_prices"
        " ORDER BY item NULLS FIRST, stock_group NULLS FIRST"
    )
    return [_cost_price(r) for r in rows]


async def create_cost_price(
    conn: asyncpg.Connection, body: CostPriceIn
) -> CostPriceSchema:
    row = await conn.fetchrow(
        f"""
        INSERT INTO tallypnl.cost_prices
            (item, stock_group, basis, value, notes)
        VALUES ($1, $2, $3, $4, $5)
        RETURNING {_COST_COLS}
        """,
        body.item, body.stock_group, body.basis, body.value, body.notes,
    )
    return _cost_price(row)


async def update_cost_price(
    conn: asyncpg.Connection, cost_id: int, body: CostPriceIn
) -> CostPriceSchema | None:
    row = await conn.fetchrow(
        f"""
        UPDATE tallypnl.cost_prices
        SET item = $2, stock_group = $3, basis = $4, value = $5, notes = $6,
            updated_at = now()
        WHERE id = $1
        RETURNING {_COST_COLS}
        """,
        cost_id,
        body.item, body.stock_group, body.basis, body.value, body.notes,
    )
    return _cost_price(row) if row else None


async def delete_cost_price(conn: asyncpg.Connection, cost_id: int) -> bool:
    return bool(
        await conn.fetchval(
            "DELETE FROM tallypnl.cost_prices WHERE id = $1 RETURNING id",
            cost_id,
        )
    )


# ── direct costs (freight etc.) ──────────────────────────────────────────────

_DIRECT_COLS = "id, name, basis, rate, stock_group, notes"


def _direct(row) -> DirectCostSchema:
    d = dict(row)
    d["rate"] = float(d["rate"])
    return DirectCostSchema(**d)


async def list_direct_costs(
    conn: asyncpg.Connection,
) -> list[DirectCostSchema]:
    rows = await conn.fetch(
        f"SELECT {_DIRECT_COLS} FROM tallypnl.direct_costs"
        " ORDER BY name, stock_group NULLS FIRST"
    )
    return [_direct(r) for r in rows]


async def create_direct_cost(
    conn: asyncpg.Connection, body: DirectCostIn
) -> DirectCostSchema:
    row = await conn.fetchrow(
        f"""
        INSERT INTO tallypnl.direct_costs
            (name, basis, rate, stock_group, notes)
        VALUES ($1, $2, $3, $4, $5)
        RETURNING {_DIRECT_COLS}
        """,
        body.name, body.basis, body.rate, body.stock_group, body.notes,
    )
    return _direct(row)


async def update_direct_cost(
    conn: asyncpg.Connection, cost_id: int, body: DirectCostIn
) -> DirectCostSchema | None:
    row = await conn.fetchrow(
        f"""
        UPDATE tallypnl.direct_costs
        SET name = $2, basis = $3, rate = $4, stock_group = $5, notes = $6,
            updated_at = now()
        WHERE id = $1
        RETURNING {_DIRECT_COLS}
        """,
        cost_id,
        body.name, body.basis, body.rate, body.stock_group, body.notes,
    )
    return _direct(row) if row else None


async def delete_direct_cost(conn: asyncpg.Connection, cost_id: int) -> bool:
    return bool(
        await conn.fetchval(
            "DELETE FROM tallypnl.direct_costs WHERE id = $1 RETURNING id",
            cost_id,
        )
    )


# ── % of sales overheads / interest ──────────────────────────────────────────

_PCT_COLS = "id, name, kind, pct, from_month, to_month, notes"


def _pct(row) -> PctCostSchema:
    d = dict(row)
    d["pct"] = float(d["pct"])
    return PctCostSchema(**d)


async def list_pct_costs(conn: asyncpg.Connection) -> list[PctCostSchema]:
    rows = await conn.fetch(
        f"SELECT {_PCT_COLS} FROM tallypnl.pct_costs"
        " ORDER BY kind DESC, name, from_month NULLS FIRST"
    )
    return [_pct(r) for r in rows]


def _pct_args(body: PctCostIn) -> list:
    return [
        body.name, body.kind, body.pct,
        body.from_month, body.to_month, body.notes,
    ]


async def create_pct_cost(
    conn: asyncpg.Connection, body: PctCostIn
) -> PctCostSchema:
    row = await conn.fetchrow(
        f"""
        INSERT INTO tallypnl.pct_costs
            (name, kind, pct, from_month, to_month, notes)
        VALUES ($1, $2, $3, $4, $5, $6)
        RETURNING {_PCT_COLS}
        """,
        *_pct_args(body),
    )
    return _pct(row)


async def update_pct_cost(
    conn: asyncpg.Connection, cost_id: int, body: PctCostIn
) -> PctCostSchema | None:
    row = await conn.fetchrow(
        f"""
        UPDATE tallypnl.pct_costs
        SET name = $2, kind = $3, pct = $4, from_month = $5, to_month = $6,
            notes = $7, updated_at = now()
        WHERE id = $1
        RETURNING {_PCT_COLS}
        """,
        cost_id,
        *_pct_args(body),
    )
    return _pct(row) if row else None


async def delete_pct_cost(conn: asyncpg.Connection, cost_id: int) -> bool:
    return bool(
        await conn.fetchval(
            "DELETE FROM tallypnl.pct_costs WHERE id = $1 RETURNING id",
            cost_id,
        )
    )
