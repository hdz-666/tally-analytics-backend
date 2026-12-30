from datetime import date
from typing import Literal

from pydantic import BaseModel, Field, field_validator

# Cash sales and invoices with no party fold into one row under this name.
CASH_PARTY = "Cash / walk-in"

MatchStatus = Literal["exact", "confirmed", "suggested", "unmatched"]


class PartyGroupSalesSchema(BaseModel):
    """Net sales (sales − credit notes, pre-tax) of one party in one stock
    group. stock_group is the item's own group; null if it has none."""
    party_name: str
    stock_group: str | None = None
    sales: float
    returns: float
    net_sales: float
    # Net quantity (sold − returned): main unit, or the requested qty_unit.
    net_qty: float = 0


class RateDiffSchema(BaseModel):
    """Credit notes with no item lines (rate differences): they can't be
    put in a stock group, so they're deducted from the party's total."""
    party_name: str
    amount: float


class FolderSendsSchema(BaseModel):
    """Everything sent (all time) to one dealer from one catalog."""
    dealer_id: int
    catalog_name: str
    stock_group: str | None = None
    folders: int
    boxes: int
    first_sent: date
    last_sent: date


class DealerMatchSchema(BaseModel):
    """How one dealer links to a Tally ledger.

    confirmed — an admin linked it to party_name
    exact     — same name as a Tally ledger; linked automatically
    suggested — best fuzzy match, waiting for an admin (not linked yet)
    unmatched — nothing close enough
    """
    dealer_id: int
    ref_id: str
    retailer: str
    location: str | None = None
    party_name: str | None = None
    confidence: int | None = None
    status: MatchStatus
    records: int
    rejected: list[str] = []


class FolderAnalysisSchema(BaseModel):
    sales: list[PartyGroupSalesSchema]
    rate_diffs: list[RateDiffSchema]
    folders: list[FolderSendsSchema]
    matches: list[DealerMatchSchema]
    # Tally ledgers a dealer can be linked to.
    parties: list[str]


class PartyIn(BaseModel):
    party_name: str = Field(min_length=1, max_length=300)

    @field_validator("party_name")
    @classmethod
    def strip(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("must not be blank")
        return v
