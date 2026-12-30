from datetime import date

import asyncpg
from fastapi import APIRouter, Depends, HTTPException, Query, status
from starlette.concurrency import run_in_threadpool

from app.core.auth import Principal, get_principal
from app.core.database import get_conn
from app.repositories import dealers_repo
from app.repositories import folder_analysis_repo as repo
from app.schemas.folder_analysis import FolderAnalysisSchema, PartyIn
from app.services.name_match import resolve_matches

# Admin only (main.py). Sales follow the date range; folders sent are
# all-time. Stock-group columns are rolled up by the page, so the category
# filter needs no round trip.
router = APIRouter()
_LINK = "/dealers/{dealer_id}/link"
_NO_CONTENT = status.HTTP_204_NO_CONTENT


@router.get("", response_model=FolderAnalysisSchema)
async def folder_analysis(
    from_date: date | None = Query(None),
    to_date: date | None = Query(None),
    qty_unit: str | None = Query(None),
    conn: asyncpg.Connection = Depends(get_conn),
):
    async with conn as c:
        dealers = await dealers_repo.get_dealers(c)
        parties = await repo.get_parties(c)
        # Fuzzy matching is CPU work; keep it off the event loop.
        matches = (
            await run_in_threadpool(resolve_matches, dealers, parties)
            if dealers else []
        )
        return FolderAnalysisSchema(
            sales=await repo.get_party_group_sales(
                c, from_date, to_date, qty_unit
            ),
            rate_diffs=await repo.get_rate_diffs(c, from_date, to_date),
            folders=await repo.get_folder_sends(c),
            matches=matches,
            parties=parties,
        )


async def _dealer(c: asyncpg.Connection, dealer_id: int) -> None:
    if not await dealers_repo.exists(c, dealer_id):
        raise HTTPException(404, "Dealer not found")


@router.put(_LINK, status_code=_NO_CONTENT)
async def link_dealer(
    dealer_id: int,
    body: PartyIn,
    conn: asyncpg.Connection = Depends(get_conn),
    principal: Principal = Depends(get_principal),
):
    """This dealer is this Tally ledger."""
    async with conn as c:
        await _dealer(c, dealer_id)
        if not await repo.is_party(c, body.party_name):
            raise HTTPException(
                422, f"{body.party_name!r} is not a Tally customer ledger"
            )
        await dealers_repo.link(c, dealer_id, body.party_name, principal.id)


@router.post("/dealers/{dealer_id}/reject", status_code=_NO_CONTENT)
async def reject_party(
    dealer_id: int,
    body: PartyIn,
    conn: asyncpg.Connection = Depends(get_conn),
):
    """This dealer is not this Tally ledger; don't suggest it again."""
    async with conn as c:
        await _dealer(c, dealer_id)
        await dealers_repo.reject(c, dealer_id, body.party_name)


@router.delete(_LINK, status_code=_NO_CONTENT)
async def reset_dealer(
    dealer_id: int,
    conn: asyncpg.Connection = Depends(get_conn),
):
    """Undo the link and every rejection for this dealer."""
    async with conn as c:
        await _dealer(c, dealer_id)
        await dealers_repo.reset(c, dealer_id)
