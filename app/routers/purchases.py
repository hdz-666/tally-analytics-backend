from datetime import date

import asyncpg
from fastapi import APIRouter, Depends, Query

from app.core.database import get_conn
from app.repositories import purchase_repo
from app.schemas.purchases import (
    ItemPurchaseSchema,
    PurchaseGroupSchema,
    SupplierPurchaseSchema,
)

# Admin only (main.py). stock_group is a list so the page can pass a
# category together with its sub-groups.
router = APIRouter()


@router.get("/by-group", response_model=list[PurchaseGroupSchema])
async def purchases_by_group(
    from_date: date | None = Query(None),
    to_date: date | None = Query(None),
    stock_group: list[str] | None = Query(None),
    qty_unit: str | None = Query(None),
    conn: asyncpg.Connection = Depends(get_conn),
):
    async with conn as c:
        return await purchase_repo.get_by_group(
            c, from_date, to_date, stock_group, qty_unit
        )


@router.get("/suppliers", response_model=list[SupplierPurchaseSchema])
async def purchases_by_supplier(
    from_date: date | None = Query(None),
    to_date: date | None = Query(None),
    stock_group: list[str] | None = Query(None),
    qty_unit: str | None = Query(None),
    conn: asyncpg.Connection = Depends(get_conn),
):
    async with conn as c:
        return await purchase_repo.get_suppliers(
            c, from_date, to_date, stock_group, qty_unit
        )


@router.get("/items", response_model=list[ItemPurchaseSchema])
async def purchases_by_item(
    from_date: date | None = Query(None),
    to_date: date | None = Query(None),
    stock_group: list[str] | None = Query(None),
    qty_unit: str | None = Query(None),
    conn: asyncpg.Connection = Depends(get_conn),
):
    async with conn as c:
        return await purchase_repo.get_items(
            c, from_date, to_date, stock_group, qty_unit
        )
