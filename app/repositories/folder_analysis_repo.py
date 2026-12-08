"""Folder Sales Analysis: net sales per party and stock group, next to the
folders and boxes each retailer has been sent. Reads the vouchers live
(no materialized view), so it's current right after a Tally sync."""

from datetime import date

import asyncpg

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
) -> list[PartyGroupSalesSchema]:
    """Sales minus credit notes, per party and the item's stock group.

    Tally stores sales lines with a negative quantity and positive amount,
    and credit-note (return) lines the other way round: positive quantity,
    negative amount. ABS() on both and a subtraction gives net sales.
    Amounts are the pre-tax taxable value, like every other sales page.
    """
    args: list = []
    filters = _date_filters(args, from_date, to_date)
    rows = await conn.fetch(
        f"""
        SELECT {_PARTY}                AS party_name,
               NULLIF(si.parent, '')   AS stock_group,
               COALESCE(SUM(ABS(i.amount)) FILTER (
                   WHERE vt.parent = 'Sales' AND i.quantity < 0), 0) AS sales,
               COALESCE(SUM(ABS(i.amount)) FILTER (
                   WHERE vt.parent = 'Credit Note'), 0)             AS returns
        FROM tallydb.trn_voucher v
        JOIN tallydb.mst_vouchertype vt
          ON vt.name = v.voucher_type AND vt.parent IN ('Sales', 'Credit Note')
        JOIN tallydb.trn_inventory i        ON i.guid = v.guid
        LEFT JOIN tallydb.mst_stock_item si ON si.name = i.item
        WHERE TRUE{filters}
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
    """All-time folders and boxes sent, per retailer name and catalog.
    Orders still in the dispatch queue haven't been sent, so they're left out."""
    rows = await conn.fetch(
        """
        SELECT TRIM(r.retailer) AS retailer,
               c.name           AS catalog_name,
               c.stock_group,
               COALESCE(SUM(r.qty) FILTER (WHERE r.type = 'folder'), 0) AS folders,
               COALESCE(SUM(r.qty) FILTER (WHERE r.type = 'box'), 0)    AS boxes,
               MIN(r.sent_on)   AS first_sent,
               MAX(r.sent_on)   AS last_sent
        FROM public.catalog_records r
        JOIN public.catalogs c ON c.id = r.catalog_id
        WHERE r.status <> 'queued'
        GROUP BY 1, 2, 3
        """
    )
    return [FolderSendsSchema(**dict(r)) for r in rows]


async def get_retailers(conn: asyncpg.Connection) -> list[dict]:
    """Each retailer name on a sent folder record, with a location and how
    many records use it — the input to name matching."""
    rows = await conn.fetch(
        """
        SELECT TRIM(retailer)  AS retailer,
               MAX(location)   AS location,
               COUNT(*)        AS records
        FROM public.catalog_records
        WHERE status <> 'queued'
        GROUP BY 1
        ORDER BY 1
        """
    )
    return [dict(r) for r in rows]


async def get_sales_parties(conn: asyncpg.Connection) -> list[str]:
    """Every party with a sales voucher, all time — what retailers can match."""
    rows = await conn.fetch(
        """
        SELECT DISTINCT v.party_name
        FROM tallydb.trn_voucher v
        WHERE v.voucher_type IN (
                SELECT name FROM tallydb.mst_vouchertype WHERE parent = 'Sales'
              )
          AND UPPER(TRIM(COALESCE(v.party_name, ''))) NOT IN ('', 'CASH')
        ORDER BY 1
        """
    )
    return [r["party_name"] for r in rows]


async def get_decisions(conn: asyncpg.Connection) -> list[dict]:
    rows = await conn.fetch(
        "SELECT retailer, party_name, status FROM public.folder_party_matches"
    )
    return [dict(r) for r in rows]


async def is_sales_party(conn: asyncpg.Connection, party: str) -> bool:
    return bool(
        await conn.fetchval(
            """
            SELECT EXISTS (
                SELECT 1 FROM tallydb.trn_voucher v
                WHERE v.party_name = $1
                  AND v.voucher_type IN (
                      SELECT name FROM tallydb.mst_vouchertype WHERE parent = 'Sales'
                  )
            )
            """,
            party,
        )
    )


async def confirm_match(
    conn: asyncpg.Connection, retailer: str, party: str, user_id: str | None
) -> None:
    """Link the retailer to this party, replacing any earlier confirmation
    and clearing a rejection of the same party."""
    async with conn.transaction():
        await conn.execute(
            """
            DELETE FROM public.folder_party_matches
            WHERE retailer = $1 AND (status = 'confirmed' OR party_name = $2)
            """,
            retailer, party,
        )
        await conn.execute(
            """
            INSERT INTO public.folder_party_matches
                (retailer, party_name, status, decided_by)
            VALUES ($1, $2, 'confirmed', $3::uuid)
            """,
            retailer, party, user_id,
        )


async def reject_match(
    conn: asyncpg.Connection, retailer: str, party: str, user_id: str | None
) -> None:
    """Record that the retailer is not this party."""
    await conn.execute(
        """
        INSERT INTO public.folder_party_matches
            (retailer, party_name, status, decided_by)
        VALUES ($1, $2, 'rejected', $3::uuid)
        ON CONFLICT (retailer, party_name) DO UPDATE
            SET status = 'rejected',
                decided_by = EXCLUDED.decided_by,
                decided_at = now()
        """,
        retailer, party, user_id,
    )


async def reset_matches(conn: asyncpg.Connection, retailer: str) -> None:
    """Forget every decision about this retailer."""
    await conn.execute(
        "DELETE FROM public.folder_party_matches WHERE retailer = $1", retailer
    )
