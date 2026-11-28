from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field, model_validator

CatalogType = Literal["folder", "box"]
RecordStatus = Literal["sent", "received", "returned"]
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
    sent_on: date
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


class RecordSchema(RecordIn):
    id: int
    catalog_name: str
    stock_group: str | None = None
    created_by: str | None = None
    created_at: datetime


class RecordSaveResult(BaseModel):
    record: RecordSchema
    # e.g. "Zurich Season 8 folder stock is now -2 ..."
    warnings: list[str] = []


class PresenceIn(BaseModel):
    presence: Presence
    checked_on: date | None = None


class ClientSchema(BaseModel):
    name: str
    # City from the Area Sales geocoding, used to pre-fill a record.
    location: str | None = None
