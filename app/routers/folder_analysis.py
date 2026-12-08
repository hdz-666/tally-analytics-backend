from datetime import date

import asyncpg
from fastapi import APIRouter, Depends, HTTPException, Query, status
from starlette.concurrency import run_in_threadpool

from app.core.auth import Principal, get_principal
from app.core.database import get_conn
from app.repositories import folder_analysis_repo as repo
from app.schemas.folder_analysis import (
    FolderAnalysisSchema,
    MatchDecisionIn,
    RetailerMatchSchema,
)
from app.services.name_match import resolve_matches

# Admin only (main.py). Sales follow the date range; folders sent are
# all-time. Stock-group columns are rolled up by the page, so the category
# filter needs no round trip.
router = APIRouter()


async def _matches(c: asyncpg.Connection) -> list[RetailerMatchSchema]:
    retailers = await repo.get_retailers(c)
    if not retailers:
        return []
    parties = await repo.get_sales_parties(c)
    decisions = await repo.get_decisions(c)
    # Fuzzy matching is CPU work; keep it off the event loop.
    rows = await run_in_threadpool(
        resolve_matches, retailers, parties, decisions
    )
    return [RetailerMatchSchema(**r) for r in rows]


@router.get("", response_model=FolderAnalysisSchema)
async def folder_analysis(
    from_date: date | None = Query(None),
    to_date: date | None = Query(None),
    conn: asyncpg.Connection = Depends(get_conn),
):
    async with conn as c:
        return FolderAnalysisSchema(
            sales=await repo.get_party_group_sales(c, from_date, to_date),
            rate_diffs=await repo.get_rate_diffs(c, from_date, to_date),
            folders=await repo.get_folder_sends(c),
            matches=await _matches(c),
        )


@router.put("/matches", status_code=status.HTTP_204_NO_CONTENT)
async def confirm_match(
    body: MatchDecisionIn,
    conn: asyncpg.Connection = Depends(get_conn),
    principal: Principal = Depends(get_principal),
):
    """This retailer is this Tally party."""
    async with conn as c:
        if not await repo.is_sales_party(c, body.party_name):
            raise HTTPException(
                422,
                f"{body.party_name!r} is not a Tally party with sales",
            )
        await repo.confirm_match(
            c, body.retailer, body.party_name, principal.id
        )


@router.post("/matches/reject", status_code=status.HTTP_204_NO_CONTENT)
async def reject_match(
    body: MatchDecisionIn,
    conn: asyncpg.Connection = Depends(get_conn),
    principal: Principal = Depends(get_principal),
):
    """This retailer is not this Tally party; don't suggest it again."""
    async with conn as c:
        await repo.reject_match(
            c, body.retailer, body.party_name, principal.id
        )


@router.delete("/matches", status_code=status.HTTP_204_NO_CONTENT)
async def reset_matches(
    retailer: str = Query(..., min_length=1),
    conn: asyncpg.Connection = Depends(get_conn),
):
    """Undo every confirmation and rejection for this retailer."""
    async with conn as c:
        await repo.reset_matches(c, retailer.strip())
