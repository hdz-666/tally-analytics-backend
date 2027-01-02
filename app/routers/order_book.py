from datetime import date

import asyncpg
from fastapi import APIRouter, Depends, HTTPException, status

from app.core.auth import (
    ACCOUNTANT,
    ADMIN,
    Principal,
    get_principal,
    require_roles,
)
from app.core.database import get_conn
from app.repositories import order_book_repo
from app.schemas.order_book import (
    CatalogIn,
    CatalogSchema,
    ClientSchema,
    DispatchIn,
    DispatchResult,
    PresenceIn,
    RecordIdsIn,
    RecordIn,
    RecordSaveResult,
    RecordSchema,
    RecordsIn,
    RecordsSaveResult,
)

# Open to every role (main.py). Catalogs: admins add/modify/delete,
# accountants modify. Records: anyone with the page, but a company exec only
# for catalogs in their categories.
router = APIRouter()

_admin = [Depends(require_roles(ADMIN))]
_catalog_editors = [Depends(require_roles(ADMIN, ACCOUNTANT))]


def _in_scope(principal: Principal, group: str | None) -> bool:
    return (
        principal.allowed_groups is None or group in principal.allowed_groups
    )


async def _check_catalog(
    conn: asyncpg.Connection, principal: Principal, catalog_id: int
) -> None:
    exists, group = await order_book_repo.get_catalog_group(conn, catalog_id)
    if not exists:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Unknown catalog"
        )
    if not _in_scope(principal, group):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="This catalog is outside your categories",
        )


async def _check_record(
    conn: asyncpg.Connection, principal: Principal, record_id: int
) -> None:
    exists, group = await order_book_repo.get_record_group(conn, record_id)
    # Out-of-scope records 404 rather than 403 so their ids don't leak.
    if not exists or not _in_scope(principal, group):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Record not found"
        )


# ── catalogs ─────────────────────────────────────────────────────────────────

@router.get("/catalogs", response_model=list[CatalogSchema])
async def list_catalogs(
    conn: asyncpg.Connection = Depends(get_conn),
    principal: Principal = Depends(get_principal),
):
    async with conn as c:
        return await order_book_repo.list_catalogs(c, principal.group_scope)


@router.post(
    "/catalogs",
    response_model=CatalogSchema,
    status_code=status.HTTP_201_CREATED,
    dependencies=_admin,
)
async def create_catalog(
    body: CatalogIn, conn: asyncpg.Connection = Depends(get_conn)
):
    async with conn as c:
        try:
            return await order_book_repo.create_catalog(c, body)
        except asyncpg.UniqueViolationError:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"A catalog named {body.name} already exists",
            )


@router.put(
    "/catalogs/{catalog_id}",
    response_model=CatalogSchema,
    dependencies=_catalog_editors,
)
async def update_catalog(
    catalog_id: int,
    body: CatalogIn,
    conn: asyncpg.Connection = Depends(get_conn),
):
    async with conn as c:
        try:
            catalog = await order_book_repo.update_catalog(c, catalog_id, body)
        except asyncpg.UniqueViolationError:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"A catalog named {body.name} already exists",
            )
    if catalog is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Catalog not found"
        )
    return catalog


@router.delete(
    "/catalogs/{catalog_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=_admin,
)
async def delete_catalog(
    catalog_id: int, conn: asyncpg.Connection = Depends(get_conn)
):
    async with conn as c:
        try:
            deleted = await order_book_repo.delete_catalog(c, catalog_id)
        except asyncpg.ForeignKeyViolationError:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="This catalog has distribution records and can't be "
                       "deleted",
            )
    if not deleted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Catalog not found"
        )


# ── distribution records ─────────────────────────────────────────────────────

@router.get("/records", response_model=list[RecordSchema])
async def list_records(
    conn: asyncpg.Connection = Depends(get_conn),
    principal: Principal = Depends(get_principal),
):
    async with conn as c:
        return await order_book_repo.list_records(c, principal.group_scope)


async def _save(
    conn: asyncpg.Connection,
    principal: Principal,
    body: RecordIn,
    record_id: int | None = None,
) -> RecordSaveResult:
    async with conn as c:
        if record_id is not None:
            await _check_record(c, principal, record_id)
        await _check_catalog(c, principal, body.catalog_id)
        record_id, warnings = await order_book_repo.save_record(
            c, body, principal.id, record_id
        )
        [record] = await order_book_repo.list_records(
            c, principal.group_scope, record_id
        )
    return RecordSaveResult(record=record, warnings=warnings)


@router.post(
    "/records",
    response_model=RecordSaveResult,
    status_code=status.HTTP_201_CREATED,
)
async def create_record(
    body: RecordIn,
    conn: asyncpg.Connection = Depends(get_conn),
    principal: Principal = Depends(get_principal),
):
    return await _save(conn, principal, body)


@router.post(
    "/records/bulk",
    response_model=RecordsSaveResult,
    status_code=status.HTTP_201_CREATED,
)
async def create_records(
    body: RecordsIn,
    conn: asyncpg.Connection = Depends(get_conn),
    principal: Principal = Depends(get_principal),
):
    """Add several records at once (one retailer's order), all or none."""
    async with conn as c:
        for catalog_id in {r.catalog_id for r in body.records}:
            await _check_catalog(c, principal, catalog_id)
        warnings = await order_book_repo.create_records(
            c, body.records, principal.id
        )
    return RecordsSaveResult(created=len(body.records), warnings=warnings)


@router.put("/records/{record_id}", response_model=RecordSaveResult)
async def update_record(
    record_id: int,
    body: RecordIn,
    conn: asyncpg.Connection = Depends(get_conn),
    principal: Principal = Depends(get_principal),
):
    return await _save(conn, principal, body, record_id)


async def _check_records(
    conn: asyncpg.Connection, principal: Principal, ids: list[int]
) -> None:
    """Every id must exist and be in the user's categories (404 otherwise,
    as for single records)."""
    groups = await order_book_repo.get_record_groups(conn, ids)
    for i in ids:
        if i not in groups or not _in_scope(principal, groups[i]):
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Record {i} not found",
            )


@router.post("/records/dispatch", response_model=DispatchResult)
async def dispatch_records(
    body: DispatchIn,
    conn: asyncpg.Connection = Depends(get_conn),
    principal: Principal = Depends(get_principal),
):
    """Mark queued orders as sent (default today) and take their copies
    out of catalog stock."""
    async with conn as c:
        await _check_records(c, principal, body.ids)
        dispatched, skipped, warnings = (
            await order_book_repo.dispatch_records(
                c, body.ids, body.sent_on or date.today()
            )
        )
    return DispatchResult(
        dispatched=dispatched, skipped=skipped, warnings=warnings
    )


@router.post(
    "/records/slips-printed", status_code=status.HTTP_204_NO_CONTENT
)
async def mark_slips_printed(
    body: RecordIdsIn,
    conn: asyncpg.Connection = Depends(get_conn),
    principal: Principal = Depends(get_principal),
):
    async with conn as c:
        await _check_records(c, principal, body.ids)
        await order_book_repo.mark_slips_printed(c, body.ids)


@router.patch(
    "/records/{record_id}/presence", status_code=status.HTTP_204_NO_CONTENT
)
async def update_presence(
    record_id: int,
    body: PresenceIn,
    conn: asyncpg.Connection = Depends(get_conn),
    principal: Principal = Depends(get_principal),
):
    async with conn as c:
        await _check_record(c, principal, record_id)
        await order_book_repo.set_presence(
            c, record_id, body.presence, body.checked_on or date.today()
        )


@router.delete(
    "/records/{record_id}", status_code=status.HTTP_204_NO_CONTENT
)
async def delete_record(
    record_id: int,
    conn: asyncpg.Connection = Depends(get_conn),
    principal: Principal = Depends(get_principal),
):
    async with conn as c:
        await _check_record(c, principal, record_id)
        await order_book_repo.delete_record(c, record_id)


# ── clients ──────────────────────────────────────────────────────────────────

@router.get("/clients", response_model=list[ClientSchema])
async def list_clients(
    conn: asyncpg.Connection = Depends(get_conn),
    principal: Principal = Depends(get_principal),
):
    async with conn as c:
        return await order_book_repo.list_clients(c, principal.group_scope)
