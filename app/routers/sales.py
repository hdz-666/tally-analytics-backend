from fastapi import APIRouter, Depends, Query
from datetime import date
import asyncpg

from app.core.auth import COMPANY_EXEC, Principal, get_principal
from app.core.database import get_conn
from app.repositories import sales_repo, sales_area_repo
from app.schemas.sales import (
    MonthlySalesSchema,
    GroupSalesSchema,
    LedgerInvoiceLineSchema,
    LedgerSalesSchema,
    TopMoverSchema,
)
from app.schemas.sales_area import (
    AreaSalesSchema,
    AreaClientSchema,
    ClientItemSchema,
    PincodeSalesSchema,
)

router = APIRouter()


@router.get("/monthly", response_model=list[MonthlySalesSchema])
async def monthly_sales(
    item: str | None = None,
    from_date: date | None = Query(None),
    to_date: date | None = Query(None),
    party: str | None = Query(None),
    qty_unit: str | None = Query(None),
    conn: asyncpg.Connection = Depends(get_conn),
    principal: Principal = Depends(get_principal),
):
    async with conn as c:
        return await sales_repo.get_monthly_sales(
            c, item, from_date, to_date, principal.group_scope, party,
            qty_unit=qty_unit,
        )


@router.get("/by-group", response_model=list[GroupSalesSchema])
async def sales_by_group(
    from_date: date | None = Query(None),
    to_date: date | None = Query(None),
    party: str | None = Query(None),
    qty_unit: str | None = Query(None),
    conn: asyncpg.Connection = Depends(get_conn),
    principal: Principal = Depends(get_principal),
):
    async with conn as c:
        return await sales_repo.get_sales_by_group(
            c, from_date, to_date, principal.group_scope, party,
            qty_unit=qty_unit,
        )


@router.get("/ledgers", response_model=list[LedgerSalesSchema])
async def ledger_sales(
    from_date: date | None = Query(None),
    to_date: date | None = Query(None),
    stock_group: list[str] | None = Query(None),
    qty_unit: str | None = Query(None),
    conn: asyncpg.Connection = Depends(get_conn),
    principal: Principal = Depends(get_principal),
):
    async with conn as c:
        return await sales_repo.get_ledger_sales(
            c, from_date, to_date, stock_group, principal.group_scope,
            qty_unit=qty_unit,
        )


# The ledger goes in the query string: party names can contain "/".
@router.get(
    "/ledgers/invoices", response_model=list[LedgerInvoiceLineSchema]
)
async def ledger_invoices(
    party: str = Query(..., min_length=1),
    from_date: date | None = Query(None),
    to_date: date | None = Query(None),
    stock_group: list[str] | None = Query(None),
    qty_unit: str | None = Query(None),
    conn: asyncpg.Connection = Depends(get_conn),
    principal: Principal = Depends(get_principal),
):
    async with conn as c:
        lines = await sales_repo.get_ledger_invoices(
            c, party, from_date, to_date, stock_group, principal.group_scope,
            qty_unit=qty_unit,
        )
    if principal.role == COMPANY_EXEC:
        # Company execs see sales totals, not per-line amounts.
        lines = [line.model_copy(update={"amount": None}) for line in lines]
    return lines


@router.get("/top-movers", response_model=list[TopMoverSchema])
async def top_movers(
    limit: int = Query(20, ge=1, le=100),
    from_date: date | None = Query(None),
    to_date: date | None = Query(None),
    stock_group: str | None = Query(None),
    qty_unit: str | None = Query(None),
    conn: asyncpg.Connection = Depends(get_conn),
    principal: Principal = Depends(get_principal),
):
    async with conn as c:
        return await sales_repo.get_top_movers(
            c, limit, from_date, to_date, stock_group,
            principal.group_scope, qty_unit=qty_unit
        )


@router.get("/by-area", response_model=list[AreaSalesSchema])
async def sales_by_area(
    from_date: date | None = Query(None),
    to_date: date | None = Query(None),
    item: str | None = Query(None),
    stock_group: list[str] | None = Query(None),
    pincode: str | None = Query(None),
    qty_unit: str | None = Query(None),
    conn: asyncpg.Connection = Depends(get_conn),
    principal: Principal = Depends(get_principal),
):
    async with conn as c:
        return await sales_area_repo.get_sales_by_area(
            c, from_date, to_date, item, stock_group, pincode,
            principal.group_scope, qty_unit=qty_unit
        )


@router.get("/by-area/{area}/clients", response_model=list[AreaClientSchema])
async def area_clients(
    area: str,
    from_date: date | None = Query(None),
    to_date: date | None = Query(None),
    item: str | None = Query(None),
    stock_group: list[str] | None = Query(None),
    pincode: str | None = Query(None),
    qty_unit: str | None = Query(None),
    conn: asyncpg.Connection = Depends(get_conn),
    principal: Principal = Depends(get_principal),
):
    async with conn as c:
        return await sales_area_repo.get_clients_in_area(
            c, area, from_date, to_date, item, stock_group, pincode,
            principal.group_scope, qty_unit=qty_unit
        )


@router.get("/by-area/{area}/pincodes", response_model=list[PincodeSalesSchema])
async def area_pincodes(
    area: str,
    from_date: date | None = Query(None),
    to_date: date | None = Query(None),
    item: str | None = Query(None),
    stock_group: list[str] | None = Query(None),
    qty_unit: str | None = Query(None),
    conn: asyncpg.Connection = Depends(get_conn),
    principal: Principal = Depends(get_principal),
):
    async with conn as c:
        return await sales_area_repo.get_pincodes_in_area(
            c, area, from_date, to_date, item, stock_group,
            principal.group_scope, qty_unit=qty_unit
        )


@router.get("/clients/{party_name}/items", response_model=list[ClientItemSchema])
async def client_items(
    party_name: str,
    from_date: date | None = Query(None),
    to_date: date | None = Query(None),
    qty_unit: str | None = Query(None),
    conn: asyncpg.Connection = Depends(get_conn),
    principal: Principal = Depends(get_principal),
):
    async with conn as c:
        return await sales_area_repo.get_items_for_client(
            c, party_name, from_date, to_date,
            principal.group_scope, qty_unit=qty_unit
        )


@router.get("/pincodes", response_model=list[PincodeSalesSchema])
async def pincodes(
    from_date: date | None = Query(None),
    to_date: date | None = Query(None),
    item: str | None = Query(None),
    stock_group: list[str] | None = Query(None),
    qty_unit: str | None = Query(None),
    conn: asyncpg.Connection = Depends(get_conn),
    principal: Principal = Depends(get_principal),
):
    async with conn as c:
        return await sales_area_repo.get_pincodes(
            c, from_date, to_date, item, stock_group,
            principal.group_scope, qty_unit=qty_unit
        )
