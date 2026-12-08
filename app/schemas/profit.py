from datetime import date
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

CostBasis = Literal["per_unit", "pct_sales"]
DirectCostBasis = Literal["pct_sales", "pct_cost", "per_unit"]
CostSource = Literal["item", "category", "default", "tally", "missing"]


def _blank_to_none(v: str | None) -> str | None:
    if v is None:
        return None
    v = v.strip()
    return v or None


# ── settings ─────────────────────────────────────────────────────────────────

class LoanIn(BaseModel):
    loan_name: str = Field(min_length=1, max_length=256)
    principal: float = Field(gt=0)
    annual_rate_pct: float = Field(ge=0, le=100)
    start_date: date
    end_date: date | None = None
    notes: str | None = Field(None, max_length=512)

    @model_validator(mode="after")
    def _dates(self):
        if self.end_date and self.end_date < self.start_date:
            raise ValueError("end_date must be on or after start_date")
        return self


class LoanSchema(LoanIn):
    id: int
    monthly_interest: float


class OverheadIn(BaseModel):
    """One cost type, added to every month from from_month to to_month
    (just from_month when to_month is empty). Re-adding a month replaces
    that month's amount for the type."""

    cost_type: str = Field(min_length=1, max_length=32)
    amount: float = Field(ge=0)
    from_month: date
    to_month: date | None = None
    notes: str | None = Field(None, max_length=512)

    @model_validator(mode="after")
    def _months(self):
        self.from_month = self.from_month.replace(day=1)
        if self.to_month:
            self.to_month = self.to_month.replace(day=1)
            if self.to_month < self.from_month:
                raise ValueError("to_month must be on or after from_month")
            months = (
                (self.to_month.year - self.from_month.year) * 12
                + self.to_month.month - self.from_month.month
            )
            if months >= 60:
                raise ValueError("Add at most 60 months at a time")
        return self


class OverheadUpdate(BaseModel):
    cost_type: str = Field(min_length=1, max_length=32)
    amount: float = Field(ge=0)
    notes: str | None = Field(None, max_length=512)


class OverheadSchema(BaseModel):
    id: int
    month: date
    cost_type: str
    amount: float
    notes: str | None = None


class CostPriceIn(BaseModel):
    """Cost for one item, one category (and its sub-groups), or — with
    neither — every product. per_unit is ₹ per unit and needs an item;
    pct_sales is cost as a % of the sale value."""

    item: str | None = Field(None, max_length=1024)
    stock_group: str | None = Field(None, max_length=1024)
    basis: CostBasis
    value: float = Field(ge=0, le=10_000_000)
    notes: str | None = Field(None, max_length=512)

    @field_validator("item", "stock_group")
    @classmethod
    def _strip(cls, v: str | None) -> str | None:
        return _blank_to_none(v)

    @model_validator(mode="after")
    def _target(self):
        if self.item and self.stock_group:
            raise ValueError("Choose an item or a category, not both")
        if self.basis == "per_unit" and not self.item:
            raise ValueError("A per-unit cost needs an item")
        if self.basis == "pct_sales" and self.value > 1000:
            raise ValueError("Cost % of sales must be 1000 or less")
        return self


class CostPriceSchema(CostPriceIn):
    id: int


class DirectCostIn(BaseModel):
    """A per-product cost line such as freight. pct_sales: % of sale value;
    pct_cost: % of product cost; per_unit: ₹ per unit sold."""

    name: str = Field(min_length=1, max_length=64)
    basis: DirectCostBasis
    rate: float = Field(ge=0, le=10_000_000)
    stock_group: str | None = Field(None, max_length=1024)
    notes: str | None = Field(None, max_length=512)

    @field_validator("stock_group")
    @classmethod
    def _strip(cls, v: str | None) -> str | None:
        return _blank_to_none(v)


class DirectCostSchema(DirectCostIn):
    id: int


class PctCostIn(BaseModel):
    """An overhead or interest charged as a % of each month's sales
    (before tax), from from_month to to_month (either may be open)."""

    name: str = Field(min_length=1, max_length=64)
    kind: Literal["overhead", "interest"]
    pct: float = Field(ge=0, le=100)
    from_month: date | None = None
    to_month: date | None = None
    notes: str | None = Field(None, max_length=512)

    @model_validator(mode="after")
    def _months(self):
        if self.from_month:
            self.from_month = self.from_month.replace(day=1)
        if self.to_month:
            self.to_month = self.to_month.replace(day=1)
        if (self.from_month and self.to_month
                and self.to_month < self.from_month):
            raise ValueError("to_month must be on or after from_month")
        return self


class PctCostSchema(PctCostIn):
    id: int


# ── report ───────────────────────────────────────────────────────────────────

class ProductProfitSchema(BaseModel):
    item: str
    stock_group: str | None = None
    sold_qty: float
    sales: float
    cost_source: CostSource
    unit_cost: float | None = None
    # Tally's average purchase rate, kept for reference when it was too
    # low to trust (e.g. goods booked in at ₹1).
    tally_rate: float | None = None
    cogs: float | None = None
    direct_costs: float | None = None
    gross_profit: float | None = None
    margin_pct: float | None = None


class MonthlyProfitSchema(BaseModel):
    month: date
    sales: float
    # Sales of products with a cost; gross profit covers only these.
    costed_sales: float
    cogs: float
    direct_costs: float
    gross_profit: float
    overheads: float
    loan_interest: float
    net_profit: float


class ProfitReportSchema(BaseModel):
    products: list[ProductProfitSchema]
    monthly: list[MonthlyProfitSchema]
    direct_cost_breakdown: dict[str, float]
    overhead_breakdown: dict[str, float]
