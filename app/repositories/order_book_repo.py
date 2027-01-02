import asyncpg

from app.repositories import dealers_repo
from app.schemas.order_book import (
    CatalogIn,
    CatalogSchema,
    ClientSchema,
    RecordIn,
    RecordSchema,
)


# Whitelisted so the column name can be interpolated safely.
_STOCK_COLUMN = {"folder": "folder_stock", "box": "box_stock"}


def _scope_clause(allowed_groups: list[str] | None, arg: int) -> str:
    """Company execs see only catalogs in their groups — never unassigned
    ones (stock_group NULL fails ANY)."""
    return "" if allowed_groups is None else f"c.stock_group = ANY(${arg})"


# ── catalogs ─────────────────────────────────────────────────────────────────

_CATALOG_COLS = (
    "c.id, c.name, c.stock_group, c.folder_stock, c.box_stock, "
    "c.version_from, c.version_to"
)


async def list_catalogs(
    conn: asyncpg.Connection, allowed_groups: list[str] | None = None
) -> list[CatalogSchema]:
    scope = _scope_clause(allowed_groups, 1)
    rows = await conn.fetch(
        f"""
        SELECT {_CATALOG_COLS} FROM public.catalogs c
        {"WHERE " + scope if scope else ""}
        ORDER BY c.name
        """,
        *([allowed_groups] if scope else []),
    )
    return [CatalogSchema(**dict(r)) for r in rows]


async def create_catalog(
    conn: asyncpg.Connection, catalog: CatalogIn
) -> CatalogSchema:
    """Raises asyncpg.UniqueViolationError if the name is taken."""
    row = await conn.fetchrow(
        f"""
        INSERT INTO public.catalogs AS c
            (name, stock_group, folder_stock, box_stock,
             version_from, version_to)
        VALUES ($1, $2, $3, $4, $5, $6)
        RETURNING {_CATALOG_COLS}
        """,
        catalog.name.strip(),
        catalog.stock_group,
        catalog.folder_stock,
        catalog.box_stock,
        catalog.version_from,
        catalog.version_to,
    )
    return CatalogSchema(**dict(row))


async def update_catalog(
    conn: asyncpg.Connection, catalog_id: int, catalog: CatalogIn
) -> CatalogSchema | None:
    row = await conn.fetchrow(
        f"""
        UPDATE public.catalogs AS c
        SET name = $2, stock_group = $3, folder_stock = $4, box_stock = $5,
            version_from = $6, version_to = $7, updated_at = now()
        WHERE c.id = $1
        RETURNING {_CATALOG_COLS}
        """,
        catalog_id,
        catalog.name.strip(),
        catalog.stock_group,
        catalog.folder_stock,
        catalog.box_stock,
        catalog.version_from,
        catalog.version_to,
    )
    return CatalogSchema(**dict(row)) if row else None


async def delete_catalog(conn: asyncpg.Connection, catalog_id: int) -> bool:
    """Raises asyncpg.ForeignKeyViolationError if any record uses it."""
    result = await conn.execute(
        "DELETE FROM public.catalogs WHERE id = $1", catalog_id
    )
    return result != "DELETE 0"


async def get_catalog_group(
    conn: asyncpg.Connection, catalog_id: int
) -> tuple[bool, str | None]:
    """(exists, stock_group) for a catalog."""
    row = await conn.fetchrow(
        "SELECT stock_group FROM public.catalogs WHERE id = $1", catalog_id
    )
    return (row is not None, row["stock_group"] if row else None)


# ── records ──────────────────────────────────────────────────────────────────

_RECORD_SELECT = """
    SELECT r.id, r.sent_on, r.ordered_on, r.catalog_id, r.retailer,
           r.location, r.type, r.qty, r.returned_qty, r.status, r.presence,
           r.presence_checked_on, r.notes, r.created_at, r.slip_printed_at,
           c.name        AS catalog_name,
           c.stock_group,
           u.email       AS created_by
    FROM public.catalog_records r
    JOIN public.catalogs c ON c.id = r.catalog_id
    LEFT JOIN auth.users u ON u.id = r.created_by
"""


async def list_records(
    conn: asyncpg.Connection,
    allowed_groups: list[str] | None = None,
    record_id: int | None = None,
) -> list[RecordSchema]:
    conditions: list[str] = []
    args: list = []
    if record_id is not None:
        args.append(record_id)
        conditions.append(f"r.id = ${len(args)}")
    if allowed_groups is not None:
        args.append(allowed_groups)
        conditions.append(_scope_clause(allowed_groups, len(args)))
    where = ("WHERE " + " AND ".join(conditions)) if conditions else ""
    rows = await conn.fetch(
        # Queued orders (no sent date) first, oldest order at the top.
        f"""{_RECORD_SELECT} {where}
        ORDER BY r.sent_on DESC NULLS FIRST, r.ordered_on, r.id DESC""",
        *args,
    )
    return [RecordSchema(**dict(r)) for r in rows]


async def get_record_group(
    conn: asyncpg.Connection, record_id: int
) -> tuple[bool, str | None]:
    """(exists, stock_group of its catalog) for a record."""
    row = await conn.fetchrow(
        """
        SELECT c.stock_group
        FROM public.catalog_records r
        JOIN public.catalogs c ON c.id = r.catalog_id
        WHERE r.id = $1
        """,
        record_id,
    )
    return (row is not None, row["stock_group"] if row else None)


async def get_record_groups(
    conn: asyncpg.Connection, ids: list[int]
) -> dict[int, str | None]:
    """{record id: stock_group of its catalog} for the ids that exist."""
    rows = await conn.fetch(
        """
        SELECT r.id, c.stock_group
        FROM public.catalog_records r
        JOIN public.catalogs c ON c.id = r.catalog_id
        WHERE r.id = ANY($1)
        """,
        ids,
    )
    return {r["id"]: r["stock_group"] for r in rows}


async def _take_stock(
    conn: asyncpg.Connection, catalog_id: int, type_: str, qty: int
) -> str | None:
    """Take qty copies out of a catalog's folder or box stock (negative puts
    them back). Stock may go below zero — sends aren't blocked when the count
    is off — but that returns a warning. Untracked stock (NULL) is left
    alone."""
    if qty == 0:
        return None
    col = _STOCK_COLUMN[type_]
    row = await conn.fetchrow(
        f"""
        UPDATE public.catalogs
        SET {col} = {col} - $2, updated_at = now()
        WHERE id = $1 AND {col} IS NOT NULL
        RETURNING name, {col} AS stock
        """,
        catalog_id,
        qty,
    )
    if row is not None and qty > 0 and row["stock"] < 0:
        return (
            f"{row['name']} {type_} stock is now {row['stock']}. "
            "Update the count in Modify Catalog if it's wrong."
        )
    return None


def _out(status: str, qty: int, returned_qty: int) -> int:
    """Copies still out with the retailer — what stock should be short by.
    A queued order hasn't left yet, so it takes nothing."""
    return 0 if status == "queued" else qty - returned_qty


async def save_record(
    conn: asyncpg.Connection,
    record: RecordIn,
    user_id: str,
    record_id: int | None = None,
) -> tuple[int, list[str]]:
    """Create (record_id None) or replace a record, moving catalog stock to
    match — all in one transaction. Returns the id and any stock warnings."""
    async with conn.transaction():
        if record_id is not None:
            old = await conn.fetchrow(
                """
                SELECT catalog_id, type, qty, returned_qty, status
                FROM public.catalog_records WHERE id = $1 FOR UPDATE
                """,
                record_id,
            )
            # Put the old copies back first, so moving a record to another
            # catalog or type is checked against the new stock on its own.
            await _take_stock(
                conn, old["catalog_id"], old["type"],
                -_out(old["status"], old["qty"], old["returned_qty"]),
            )
        warning = await _take_stock(
            conn, record.catalog_id, record.type,
            _out(record.status, record.qty, record.returned_qty),
        )

        # Every record belongs to a dealer (name + town), created on first
        # use; the dealer is what gets linked to a Tally ledger.
        dealer_id = await dealers_repo.ensure_dealer(
            conn, record.retailer, record.location
        )
        values = (
            record.sent_on, record.ordered_on, record.catalog_id,
            record.retailer.strip(),
            record.location, record.type, record.qty, record.returned_qty,
            record.status, record.presence, record.presence_checked_on,
            record.notes, dealer_id,
        )
        if record_id is None:
            record_id = await conn.fetchval(
                """
                INSERT INTO public.catalog_records
                    (sent_on, ordered_on, catalog_id, retailer, location,
                     type, qty, returned_qty, status, presence,
                     presence_checked_on, notes, dealer_id, created_by)
                VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12,
                        $13, $14::uuid)
                RETURNING id
                """,
                *values,
                user_id,
            )
        else:
            await conn.execute(
                """
                UPDATE public.catalog_records
                SET sent_on = $2, ordered_on = $3, catalog_id = $4,
                    retailer = $5, location = $6, type = $7, qty = $8,
                    returned_qty = $9, status = $10, presence = $11,
                    presence_checked_on = $12, notes = $13,
                    dealer_id = $14, updated_at = now()
                WHERE id = $1
                """,
                record_id,
                *values,
            )
    return record_id, [warning] if warning else []


async def create_records(
    conn: asyncpg.Connection, records: list[RecordIn], user_id: str
) -> list[str]:
    """Create several records, all or none. Returns any stock warnings."""
    warnings: list[str] = []
    async with conn.transaction():
        for record in records:
            _, w = await save_record(conn, record, user_id)
            warnings.extend(w)
    return warnings


async def set_presence(
    conn: asyncpg.Connection, record_id: int, presence: str, checked_on
) -> None:
    await conn.execute(
        """
        UPDATE public.catalog_records
        SET presence = $2, presence_checked_on = $3, updated_at = now()
        WHERE id = $1
        """,
        record_id,
        presence,
        checked_on,
    )


async def delete_record(conn: asyncpg.Connection, record_id: int) -> None:
    """Delete a record, returning its copies to stock — deleting undoes an
    entry made in error."""
    async with conn.transaction():
        old = await conn.fetchrow(
            """
            DELETE FROM public.catalog_records WHERE id = $1
            RETURNING catalog_id, type, qty, returned_qty, status
            """,
            record_id,
        )
        if old:
            await _take_stock(
                conn, old["catalog_id"], old["type"],
                -_out(old["status"], old["qty"], old["returned_qty"]),
            )


async def dispatch_records(
    conn: asyncpg.Connection, ids: list[int], sent_on
) -> tuple[int, int, list[str]]:
    """Mark queued orders as sent on sent_on, taking their copies out of
    catalog stock. Records that aren't queued are left alone. Returns
    (dispatched, skipped, stock warnings)."""
    warnings: list[str] = []
    async with conn.transaction():
        rows = await conn.fetch(
            """
            SELECT id, catalog_id, type, qty
            FROM public.catalog_records
            WHERE id = ANY($1) AND status = 'queued'
            ORDER BY id
            FOR UPDATE
            """,
            ids,
        )
        for r in rows:
            w = await _take_stock(conn, r["catalog_id"], r["type"], r["qty"])
            if w and w not in warnings:
                warnings.append(w)
        if rows:
            await conn.execute(
                """
                UPDATE public.catalog_records
                SET status = 'sent', sent_on = $2, updated_at = now()
                WHERE id = ANY($1)
                """,
                [r["id"] for r in rows],
                sent_on,
            )
    return len(rows), len(set(ids)) - len(rows), warnings


async def mark_slips_printed(conn: asyncpg.Connection, ids: list[int]) -> None:
    await conn.execute(
        """
        UPDATE public.catalog_records
        SET slip_printed_at = now()
        WHERE id = ANY($1)
        """,
        ids,
    )


# ── clients ──────────────────────────────────────────────────────────────────

async def list_clients(
    conn: asyncpg.Connection, allowed_groups: list[str] | None = None
) -> list[ClientSchema]:
    """Party names from Tally sales vouchers, with their geocoded city. A
    company exec only gets the parties who bought from their own groups."""
    scope = ""
    args: list = []
    if allowed_groups is not None:
        args.append(allowed_groups)
        scope = """
              AND EXISTS (
                  SELECT 1
                  FROM tallydb.trn_inventory i
                  JOIN tallydb.mst_stock_item s ON s.name = i.item
                  WHERE i.guid = v.guid AND s.parent = ANY($1)
              )"""
    rows = await conn.fetch(
        f"""
        SELECT DISTINCT v.party_name AS name, pa.area AS location
        FROM tallydb.trn_voucher v
        LEFT JOIN public.party_area pa ON pa.party_name = v.party_name
        WHERE v.voucher_type IN (
                SELECT name FROM tallydb.mst_vouchertype
                WHERE parent = 'Sales'
            )
          AND COALESCE(v.party_name, '') <> ''
          {scope}
        ORDER BY 1
        """,
        *args,
    )
    return [ClientSchema(**dict(r)) for r in rows]
