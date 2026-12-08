"""Product-wise gross profit and monthly net profit.

Pure functions: the router loads the rows, this module does the maths.

Cost of a product, most specific first:
  1. a cost price set for the item
  2. a cost price set for its category (nearest stock group up the tree)
  3. the default cost price (no item, no category)
  4. Tally's average purchase rate — unless it is below SUSPECT_RATIO of the
     product's average sale rate, which means goods were booked in at a
     token rate (₹1) rather than their real cost
Overheads and interest are fixed monthly amounts, loans (amount × yearly
rate ÷ 12), or a % of each month's sales (pct_costs).

Products with none of these are "missing": their sales are reported but
left out of gross profit, so they don't show up as 100% margin.
"""
from collections import defaultdict
from dataclasses import dataclass
from datetime import date

from app.schemas.profit import (
    CostPriceSchema,
    DirectCostSchema,
    LoanSchema,
    MonthlyProfitSchema,
    PctCostSchema,
    OverheadSchema,
    ProductProfitSchema,
    ProfitReportSchema,
)

SUSPECT_RATIO = 0.10


@dataclass
class SalesLine:
    month: date
    item: str
    stock_group: str | None
    qty: float
    amount: float


def month_starts(from_date: date, to_date: date) -> list[date]:
    months = []
    m = from_date.replace(day=1)
    while m <= to_date:
        months.append(m)
        m = date(m.year + m.month // 12, m.month % 12 + 1, 1)
    return months


def _month_end(m: date) -> date:
    nxt = date(m.year + m.month // 12, m.month % 12 + 1, 1)
    return date.fromordinal(nxt.toordinal() - 1)


def group_chain(
    group: str | None, parents: dict[str, str | None]
) -> list[str]:
    """The group and every group above it, nearest first."""
    chain: list[str] = []
    while group and group not in chain:
        chain.append(group)
        group = parents.get(group)
    return chain


def monthly_interest(loan: LoanSchema | dict) -> float:
    if isinstance(loan, dict):
        return loan["principal"] * loan["annual_rate_pct"] / 1200
    return loan.principal * loan.annual_rate_pct / 1200


def _loan_active(loan: LoanSchema, month: date) -> bool:
    return loan.start_date <= _month_end(month) and (
        loan.end_date is None or loan.end_date >= month
    )


def _pct_active(cost: PctCostSchema, month: date) -> bool:
    return (cost.from_month is None or cost.from_month <= month) and (
        cost.to_month is None or cost.to_month >= month
    )


@dataclass
class _Cost:
    source: str
    basis: str | None = None  # per_unit | pct_sales (None when missing)
    value: float = 0.0
    tally_rate: float | None = None

    def cogs(self, qty: float, amount: float) -> float:
        if self.basis == "pct_sales":
            return amount * self.value / 100
        return qty * self.value


def _resolve_cost(
    item: str,
    chain: list[str],
    sold_qty: float,
    sales: float,
    item_rules: dict[str, CostPriceSchema],
    group_rules: dict[str, CostPriceSchema],
    default: CostPriceSchema | None,
    tally_costs: dict[str, float],
) -> _Cost:
    if item in item_rules:
        r = item_rules[item]
        return _Cost("item", r.basis, r.value)
    for g in chain:
        if g in group_rules:
            r = group_rules[g]
            return _Cost("category", r.basis, r.value)
    if default:
        return _Cost("default", default.basis, default.value)

    rate = tally_costs.get(item)
    avg_sale = sales / sold_qty if sold_qty else 0
    if rate and rate > 0 and (
        avg_sale <= 0 or rate >= SUSPECT_RATIO * avg_sale
    ):
        return _Cost("tally", "per_unit", rate)
    return _Cost("missing", tally_rate=rate if rate else None)


def _direct_cost(rule: DirectCostSchema, qty: float, amount: float,
                 cogs: float) -> float:
    if rule.basis == "pct_sales":
        return amount * rule.rate / 100
    if rule.basis == "pct_cost":
        return cogs * rule.rate / 100
    return qty * rule.rate


def build_report(
    lines: list[SalesLine],
    months: list[date],
    group_parents: dict[str, str | None],
    tally_costs: dict[str, float],
    cost_prices: list[CostPriceSchema],
    direct_costs: list[DirectCostSchema],
    overheads: list[OverheadSchema],
    loans: list[LoanSchema],
    pct_costs: list[PctCostSchema] = (),
) -> ProfitReportSchema:
    item_rules = {r.item: r for r in cost_prices if r.item}
    group_rules = {r.stock_group: r for r in cost_prices if r.stock_group}
    default = next(
        (r for r in cost_prices if not r.item and not r.stock_group), None
    )

    # Product totals first: the Tally-rate check uses the period's average
    # sale rate, so it needs the whole period, not one month.
    by_item: dict[str, list[SalesLine]] = defaultdict(list)
    for line in lines:
        by_item[line.item].append(line)

    products: list[ProductProfitSchema] = []
    month_rows: dict[date, dict[str, float]] = {
        m: defaultdict(float) for m in months
    }
    dc_breakdown: dict[str, float] = defaultdict(float)

    for item, item_lines in by_item.items():
        group = item_lines[0].stock_group
        chain = group_chain(group, group_parents)
        qty = sum(ln.qty for ln in item_lines)
        sales = sum(ln.amount for ln in item_lines)
        cost = _resolve_cost(
            item, chain, qty, sales,
            item_rules, group_rules, default, tally_costs,
        )
        rules = [
            r for r in direct_costs
            if r.stock_group is None or r.stock_group in chain
        ]
        costed = cost.source != "missing"

        cogs = dc = 0.0
        for ln in item_lines:
            row = month_rows.setdefault(ln.month, defaultdict(float))
            row["sales"] += ln.amount
            if not costed:
                continue
            line_cogs = cost.cogs(ln.qty, ln.amount)
            line_dc = 0.0
            for r in rules:
                c = _direct_cost(r, ln.qty, ln.amount, line_cogs)
                dc_breakdown[r.name] += c
                line_dc += c
            row["costed_sales"] += ln.amount
            row["cogs"] += line_cogs
            row["direct_costs"] += line_dc
            cogs += line_cogs
            dc += line_dc

        gp = sales - cogs - dc if costed else None
        products.append(
            ProductProfitSchema(
                item=item,
                stock_group=group,
                sold_qty=qty,
                sales=round(sales, 2),
                cost_source=cost.source,
                unit_cost=(
                    round(cogs / qty, 2) if costed and qty else None
                ),
                tally_rate=cost.tally_rate,
                cogs=round(cogs, 2) if costed else None,
                direct_costs=round(dc, 2) if costed else None,
                gross_profit=round(gp, 2) if gp is not None else None,
                margin_pct=(
                    round(gp / sales * 100, 2)
                    if gp is not None and sales else None
                ),
            )
        )

    oh_breakdown: dict[str, float] = defaultdict(float)
    for oh in overheads:
        month_rows.setdefault(oh.month, defaultdict(float))
        month_rows[oh.month]["overheads"] += oh.amount
        oh_breakdown[oh.cost_type] += oh.amount

    monthly = []
    for m in sorted(month_rows):
        row = month_rows[m]
        interest = sum(monthly_interest(ln) for ln in loans
                       if _loan_active(ln, m))
        for pc in pct_costs:
            if not _pct_active(pc, m):
                continue
            amount = row["sales"] * pc.pct / 100
            if pc.kind == "interest":
                interest += amount
            else:
                row["overheads"] += amount
                oh_breakdown[pc.name] += amount
        gp = row["costed_sales"] - row["cogs"] - row["direct_costs"]
        monthly.append(
            MonthlyProfitSchema(
                month=m,
                sales=round(row["sales"], 2),
                costed_sales=round(row["costed_sales"], 2),
                cogs=round(row["cogs"], 2),
                direct_costs=round(row["direct_costs"], 2),
                gross_profit=round(gp, 2),
                overheads=round(row["overheads"], 2),
                loan_interest=round(interest, 2),
                net_profit=round(gp - row["overheads"] - interest, 2),
            )
        )

    products.sort(key=lambda p: p.sales, reverse=True)
    return ProfitReportSchema(
        products=products,
        monthly=monthly,
        direct_cost_breakdown={
            k: round(v, 2) for k, v in dc_breakdown.items()
        },
        overhead_breakdown={k: round(v, 2) for k, v in oh_breakdown.items()},
    )
