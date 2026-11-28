from pydantic import BaseModel
from datetime import date


class MonthlySalesSchema(BaseModel):
    month: date
    item: str
    stock_group: str | None = None
    sold_qty: float
    sold_amount: float


class GroupSalesSchema(BaseModel):
    month: date
    stock_group: str
    sold_qty: float
    sold_amount: float


class TopMoverSchema(BaseModel):
    item: str
    stock_group: str | None = None
    total_qty: float
    total_amount: float
    months_active: int


class LedgerSalesSchema(BaseModel):
    party_name: str
    sold_amount: float
    sold_qty: float
    item_count: int
    invoice_count: int
    last_sale: date


class LedgerInvoiceLineSchema(BaseModel):
    voucher_id: str
    sold_on: date
    voucher_number: str | None = None
    voucher_type: str
    item: str
    stock_group: str | None = None
    qty: float
    # None for company execs — they see sales totals, not line amounts.
    amount: float | None = None
