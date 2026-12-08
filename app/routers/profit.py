from datetime import date

import asyncpg
from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.core.database import get_conn
from app.repositories import profit_repo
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
    ProfitReportSchema,
)
from app.services.profit import build_report, month_starts

# Admin only (main.py): costs, margins and loans.
router = APIRouter()


def _not_found(what: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_404_NOT_FOUND, detail=f"{what} not found"
    )


def _bad_request(detail: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST, detail=detail
    )


# ── report ───────────────────────────────────────────────────────────────────

@router.get("/report", response_model=ProfitReportSchema)
async def profit_report(
    from_date: date | None = Query(None),
    to_date: date | None = Query(None),
    stock_group: list[str] | None = Query(None),
    conn: asyncpg.Connection = Depends(get_conn),
):
    async with conn as c:
        lines = await profit_repo.get_sales_lines(
            c, from_date, to_date, stock_group
        )
        tally_costs = await profit_repo.get_tally_unit_costs(
            c, sorted({ln.item for ln in lines})
        )
        parents = await profit_repo.get_group_parents(c)
        cost_prices = await profit_repo.list_cost_prices(c)
        direct_costs = await profit_repo.list_direct_costs(c)
        pct_costs = await profit_repo.list_pct_costs(c)
        # Fixed overheads and loans are company-wide: they can't be charged
        # to one category, so a category view keeps only the % of sales
        # costs, which scale with that category's sales.
        if stock_group:
            overheads, loans = [], []
        else:
            overheads = await profit_repo.list_overheads(
                c, from_date, to_date
            )
            loans = await profit_repo.list_loans(c)

    months = (
        month_starts(from_date, to_date)
        if from_date and to_date
        else sorted({ln.month for ln in lines})
    )
    return build_report(
        lines, months, parents, tally_costs,
        cost_prices, direct_costs, overheads, loans, pct_costs,
    )


# ── loans ────────────────────────────────────────────────────────────────────

@router.get("/loans", response_model=list[LoanSchema])
async def list_loans(conn: asyncpg.Connection = Depends(get_conn)):
    async with conn as c:
        return await profit_repo.list_loans(c)


@router.post(
    "/loans", response_model=LoanSchema, status_code=status.HTTP_201_CREATED
)
async def create_loan(
    body: LoanIn, conn: asyncpg.Connection = Depends(get_conn)
):
    async with conn as c:
        return await profit_repo.create_loan(c, body)


@router.put("/loans/{loan_id}", response_model=LoanSchema)
async def update_loan(
    loan_id: int, body: LoanIn, conn: asyncpg.Connection = Depends(get_conn)
):
    async with conn as c:
        loan = await profit_repo.update_loan(c, loan_id, body)
    if loan is None:
        raise _not_found("Loan")
    return loan


@router.delete("/loans/{loan_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_loan(
    loan_id: int, conn: asyncpg.Connection = Depends(get_conn)
):
    async with conn as c:
        if not await profit_repo.delete_loan(c, loan_id):
            raise _not_found("Loan")


# ── overheads ────────────────────────────────────────────────────────────────

@router.get("/overheads", response_model=list[OverheadSchema])
async def list_overheads(
    from_date: date | None = Query(None),
    to_date: date | None = Query(None),
    conn: asyncpg.Connection = Depends(get_conn),
):
    async with conn as c:
        return await profit_repo.list_overheads(c, from_date, to_date)


@router.post(
    "/overheads",
    response_model=list[OverheadSchema],
    status_code=status.HTTP_201_CREATED,
)
async def add_overheads(
    body: OverheadIn, conn: asyncpg.Connection = Depends(get_conn)
):
    async with conn as c:
        return await profit_repo.add_overheads(c, body)


@router.put("/overheads/{overhead_id}", response_model=OverheadSchema)
async def update_overhead(
    overhead_id: int,
    body: OverheadUpdate,
    conn: asyncpg.Connection = Depends(get_conn),
):
    async with conn as c:
        try:
            row = await profit_repo.update_overhead(c, overhead_id, body)
        except asyncpg.UniqueViolationError:
            raise _bad_request(
                f"That month already has a {body.cost_type} cost"
            )
    if row is None:
        raise _not_found("Overhead")
    return row


@router.delete(
    "/overheads/{overhead_id}", status_code=status.HTTP_204_NO_CONTENT
)
async def delete_overhead(
    overhead_id: int, conn: asyncpg.Connection = Depends(get_conn)
):
    async with conn as c:
        if not await profit_repo.delete_overhead(c, overhead_id):
            raise _not_found("Overhead")


# ── cost prices ──────────────────────────────────────────────────────────────

_DUPLICATE_COST = "A cost price for this item or category already exists"


@router.get("/cost-prices", response_model=list[CostPriceSchema])
async def list_cost_prices(conn: asyncpg.Connection = Depends(get_conn)):
    async with conn as c:
        return await profit_repo.list_cost_prices(c)


@router.post(
    "/cost-prices",
    response_model=CostPriceSchema,
    status_code=status.HTTP_201_CREATED,
)
async def create_cost_price(
    body: CostPriceIn, conn: asyncpg.Connection = Depends(get_conn)
):
    async with conn as c:
        try:
            return await profit_repo.create_cost_price(c, body)
        except asyncpg.UniqueViolationError:
            raise _bad_request(_DUPLICATE_COST)


@router.put("/cost-prices/{cost_id}", response_model=CostPriceSchema)
async def update_cost_price(
    cost_id: int,
    body: CostPriceIn,
    conn: asyncpg.Connection = Depends(get_conn),
):
    async with conn as c:
        try:
            row = await profit_repo.update_cost_price(c, cost_id, body)
        except asyncpg.UniqueViolationError:
            raise _bad_request(_DUPLICATE_COST)
    if row is None:
        raise _not_found("Cost price")
    return row


@router.delete(
    "/cost-prices/{cost_id}", status_code=status.HTTP_204_NO_CONTENT
)
async def delete_cost_price(
    cost_id: int, conn: asyncpg.Connection = Depends(get_conn)
):
    async with conn as c:
        if not await profit_repo.delete_cost_price(c, cost_id):
            raise _not_found("Cost price")


# ── direct costs ─────────────────────────────────────────────────────────────

@router.get("/direct-costs", response_model=list[DirectCostSchema])
async def list_direct_costs(conn: asyncpg.Connection = Depends(get_conn)):
    async with conn as c:
        return await profit_repo.list_direct_costs(c)


@router.post(
    "/direct-costs",
    response_model=DirectCostSchema,
    status_code=status.HTTP_201_CREATED,
)
async def create_direct_cost(
    body: DirectCostIn, conn: asyncpg.Connection = Depends(get_conn)
):
    async with conn as c:
        return await profit_repo.create_direct_cost(c, body)


@router.put("/direct-costs/{cost_id}", response_model=DirectCostSchema)
async def update_direct_cost(
    cost_id: int,
    body: DirectCostIn,
    conn: asyncpg.Connection = Depends(get_conn),
):
    async with conn as c:
        row = await profit_repo.update_direct_cost(c, cost_id, body)
    if row is None:
        raise _not_found("Direct cost")
    return row


@router.delete(
    "/direct-costs/{cost_id}", status_code=status.HTTP_204_NO_CONTENT
)
async def delete_direct_cost(
    cost_id: int, conn: asyncpg.Connection = Depends(get_conn)
):
    async with conn as c:
        if not await profit_repo.delete_direct_cost(c, cost_id):
            raise _not_found("Direct cost")


# ── % of sales overheads / interest ──────────────────────────────────────────

@router.get("/pct-costs", response_model=list[PctCostSchema])
async def list_pct_costs(conn: asyncpg.Connection = Depends(get_conn)):
    async with conn as c:
        return await profit_repo.list_pct_costs(c)


@router.post(
    "/pct-costs",
    response_model=PctCostSchema,
    status_code=status.HTTP_201_CREATED,
)
async def create_pct_cost(
    body: PctCostIn, conn: asyncpg.Connection = Depends(get_conn)
):
    async with conn as c:
        return await profit_repo.create_pct_cost(c, body)


@router.put("/pct-costs/{cost_id}", response_model=PctCostSchema)
async def update_pct_cost(
    cost_id: int,
    body: PctCostIn,
    conn: asyncpg.Connection = Depends(get_conn),
):
    async with conn as c:
        row = await profit_repo.update_pct_cost(c, cost_id, body)
    if row is None:
        raise _not_found("Percentage cost")
    return row


@router.delete(
    "/pct-costs/{cost_id}", status_code=status.HTTP_204_NO_CONTENT
)
async def delete_pct_cost(
    cost_id: int, conn: asyncpg.Connection = Depends(get_conn)
):
    async with conn as c:
        if not await profit_repo.delete_pct_cost(c, cost_id):
            raise _not_found("Percentage cost")
