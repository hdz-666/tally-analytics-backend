"""Dealers: everyone folders are sent to, one row per name + town, each
with a ref ID (D0042) and an optional link to a Tally ledger. The link is
loose on purpose — a dealer can get catalogs before they're in Tally, and a
ledger can exist before any catalog goes out."""

import asyncpg


def clean(name: str, location: str | None) -> tuple[str, str | None]:
    """The dealer key as stored: trimmed name, blank town as NULL."""
    return name.strip(), (location or "").strip() or None


async def ensure_dealer(
    conn: asyncpg.Connection,
    name: str,
    location: str | None,
    tally_party: str | None = None,
) -> int:
    """The id of the dealer with this name and town (case-insensitive),
    creating it if new. tally_party links a new or not-yet-linked dealer;
    an existing link is never overwritten."""
    name, location = clean(name, location)
    # Look first: an INSERT that hits the conflict still burns a sequence
    # number, which would leave gaps in the ref IDs on every save.
    found = await conn.fetchrow(
        """
        SELECT id, tally_party FROM public.dealers
        WHERE upper(name) = upper($1)
          AND upper(COALESCE(location, '')) = upper(COALESCE($2, ''))
        """,
        name, location,
    )
    if found and (found["tally_party"] or not tally_party):
        return found["id"]
    return await conn.fetchval(
        """
        INSERT INTO public.dealers (name, location, tally_party, linked_at)
        VALUES ($1, $2, $3, CASE WHEN $3::text IS NULL THEN NULL ELSE now() END)
        ON CONFLICT ((upper(name)), (upper(COALESCE(location, ''))))
        DO UPDATE SET
            tally_party = COALESCE(public.dealers.tally_party, EXCLUDED.tally_party),
            linked_at   = COALESCE(public.dealers.linked_at, EXCLUDED.linked_at)
        RETURNING id
        """,
        name, location, tally_party,
    )


async def get_dealers(conn: asyncpg.Connection) -> list[dict]:
    """Every dealer, with how many sent (not queued) records it has."""
    rows = await conn.fetch(
        """
        SELECT d.id, d.ref_id, d.name, d.location, d.tally_party,
               d.rejected_parties,
               COUNT(r.id) FILTER (WHERE r.status <> 'queued') AS records
        FROM public.dealers d
        LEFT JOIN public.catalog_records r ON r.dealer_id = d.id
        GROUP BY d.id
        ORDER BY upper(d.name), upper(COALESCE(d.location, ''))
        """
    )
    return [dict(r) for r in rows]


async def exists(conn: asyncpg.Connection, dealer_id: int) -> bool:
    return bool(await conn.fetchval(
        "SELECT EXISTS (SELECT 1 FROM public.dealers WHERE id = $1)", dealer_id
    ))


async def link(
    conn: asyncpg.Connection, dealer_id: int, party: str, user_id: str | None
) -> None:
    """This dealer is this Tally ledger (and no longer a rejected one)."""
    await conn.execute(
        """
        UPDATE public.dealers
        SET tally_party = $2,
            rejected_parties = array_remove(rejected_parties, $2),
            linked_by = $3::uuid, linked_at = now(), updated_at = now()
        WHERE id = $1
        """,
        dealer_id, party, user_id,
    )


async def reject(conn: asyncpg.Connection, dealer_id: int, party: str) -> None:
    """This dealer is not this ledger: unlink it if linked, never suggest it."""
    await conn.execute(
        """
        UPDATE public.dealers
        SET rejected_parties = CASE
                WHEN $2 = ANY(rejected_parties) THEN rejected_parties
                ELSE array_append(rejected_parties, $2) END,
            tally_party = NULLIF(tally_party, $2),
            updated_at = now()
        WHERE id = $1
        """,
        dealer_id, party,
    )


async def reset(conn: asyncpg.Connection, dealer_id: int) -> None:
    """Forget the link and every rejection."""
    await conn.execute(
        """
        UPDATE public.dealers
        SET tally_party = NULL, rejected_parties = '{}',
            linked_by = NULL, linked_at = NULL, updated_at = now()
        WHERE id = $1
        """,
        dealer_id,
    )
