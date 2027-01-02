from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field, model_validator

CatalogType = Literal["folder", "box"]
# queued = ordered but not dispatched yet: no sent date, and it doesn't touch
# catalog stock until it's dispatched.
RecordStatus = Literal["queued", "sent", "received", "returned"]
# Whether the catalog is still at the retailer's shop, as last checked.
Presence = Literal["present", "missing", "unknown"]


# ── catalogs ─────────────────────────────────────────────────────────────────

class CatalogIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    # Tally stock group (brand) the catalog belongs to; scopes company execs.
    # Empty for catalogs not yet assigned — only staff see those.
    stock_group: str | None = Field(None, max_length=1024)
    # Copies on hand; None = not tracked. May be negative — sends are never
    # blocked on stock, only warned about.
    folder_stock: int | None = None
    box_stock: int | None = None
    version_from: int | None = Field(None, ge=1900, le=2200)
    version_to: int | None = Field(None, ge=1900, le=2200)

    @model_validator(mode="after")
    def check_years(self):
        if (
            self.version_from is not None
            and self.version_to is not None
            and self.version_to < self.version_from
        ):
            raise ValueError("version_to must not be before version_from")
        return self


class CatalogSchema(CatalogIn):
    id: int


# ── distribution records ─────────────────────────────────────────────────────

class RecordIn(BaseModel):
    # Required once dispatched; empty while queued.
    sent_on: date | None = None
    # When the order was taken; defaults to today for queued orders.
    ordered_on: date | None = None
    catalog_id: int
    retailer: str = Field(min_length=1, max_length=1024)
    location: str | None = Field(None, max_length=256)
    type: CatalogType
    qty: int = Field(gt=0)
    returned_qty: int = Field(0, ge=0)
    status: RecordStatus = "sent"
    presence: Presence = "unknown"
    presence_checked_on: date | None = None
    notes: str | None = Field(None, max_length=4000)

    @model_validator(mode="after")
    def check_returned(self):
        if self.returned_qty > self.qty:
            raise ValueError("Returned quantity exceeds the quantity sent")
        return self

    @model_validator(mode="after")
    def check_dispatch(self):
        if self.status == "queued":
            if self.returned_qty:
                raise ValueError("An order still to dispatch can't have returns")
            # Not sent yet, so no sent date; the order date defaults to today.
            self.sent_on = None
            self.ordered_on = self.ordered_on or date.today()
        elif self.sent_on is None:
            raise ValueError("Date sent is required once dispatched")
        return self


class RecordSchema(RecordIn):
    id: int
    catalog_name: str
    stock_group: str | None = None
    created_by: str | None = None
    created_at: datetime
    # When this order's dispatch slip was last printed.
    slip_printed_at: datetime | None = None

    # Stored rows are trusted as-is (older records have no order date).
    @model_validator(mode="after")
    def check_dispatch(self):
        return self


class RecordSaveResult(BaseModel):
    record: RecordSchema
    # e.g. "Zurich Season 8 folder stock is now -2 ..."
    warnings: list[str] = []


class RecordsIn(BaseModel):
    """Several records saved together, e.g. one retailer's order."""
    records: list[RecordIn] = Field(min_length=1, max_length=100)


class RecordsSaveResult(BaseModel):
    created: int
    warnings: list[str] = []


class RecordIdsIn(BaseModel):
    ids: list[int] = Field(min_length=1, max_length=500)


class DispatchIn(RecordIdsIn):
    # Defaults to today.
    sent_on: date | None = None


class DispatchResult(BaseModel):
    dispatched: int
    # Selected records that weren't queued (already dispatched).
    skipped: int
    warnings: list[str] = []


class PresenceIn(BaseModel):
    presence: Presence
    checked_on: date | None = None


class ClientSchema(BaseModel):
    name: str
    # City from the Area Sales geocoding, used to pre-fill a record.
    location: str | None = None
