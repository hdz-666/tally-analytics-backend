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


class RateDiffSchema(BaseModel):
    """Credit notes with no item lines (rate differences): they can't be
    put in a stock group, so they're deducted from the party's total."""
    party_name: str
    amount: float


class FolderSendsSchema(BaseModel):
    """Everything sent (all time) under one retailer name and catalog."""
    retailer: str
    catalog_name: str
    stock_group: str | None = None
    folders: int
    boxes: int
    first_sent: date
    last_sent: date


class RetailerMatchSchema(BaseModel):
    """How one folder-record retailer name links to a Tally party.

    exact     — same name as a Tally party; linked automatically
    confirmed — an admin confirmed party_name
    suggested — best fuzzy match, waiting for an admin (not linked yet)
    unmatched — nothing close enough
    """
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
    matches: list[RetailerMatchSchema]


class MatchDecisionIn(BaseModel):
    retailer: str = Field(min_length=1, max_length=300)
    party_name: str = Field(min_length=1, max_length=300)

    @field_validator("retailer", "party_name")
    @classmethod
    def strip(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("must not be blank")
        return v
