from datetime import date

from pydantic import BaseModel


class PurchaseGroupSchema(BaseModel):
    month: date
    stock_group: str
    purchased_qty: float
    purchased_amount: float


class SupplierPurchaseSchema(BaseModel):
    party_name: str
    purchased_amount: float
    purchased_qty: float
    item_count: int
    invoice_count: int
    last_purchase: date


class ItemPurchaseSchema(BaseModel):
    item: str
    stock_group: str | None = None
    purchased_qty: float
    purchased_amount: float
    avg_rate: float | None = None
    invoice_count: int
    last_purchase: date
