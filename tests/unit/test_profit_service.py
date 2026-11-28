from datetime import date

import pytest

from app.schemas.profit import (
    CostPriceSchema,
    DirectCostSchema,
    LoanSchema,
    OverheadSchema,
    PctCostSchema,
)
from app.services.profit import (
    SalesLine,
    build_report,
    group_chain,
    month_starts,
)

APR, MAY, JUN = date(2026, 4, 1), date(2026, 5, 1), date(2026, 6, 1)
PARENTS = {"Gloirio Vintex": "Gloirio", "Gloirio": None, "Trend": None}


def line(item, month=APR, qty=10.0, amount=1000.0, group="Gloirio Vintex"):
    return SalesLine(month, item, group, qty, amount)


def cost(id, basis, value, item=None, group=None):
    return CostPriceSchema(
        id=id, item=item, stock_group=group, basis=basis, value=value
    )


def report(lines, months=(APR,), costs=(), directs=(), overheads=(),
           loans=(), tally=None, pcts=()):
    return build_report(
        list(lines), list(months), PARENTS, tally or {},
        list(costs), list(directs), list(overheads), list(loans),
        list(pcts),
    )


def product(rep, item):
    return next(p for p in rep.products if p.item == item)


def test_month_starts_spans_year_end():
    assert month_starts(date(2026, 11, 15), date(2027, 2, 1)) == [
        date(2026, 11, 1), date(2026, 12, 1), date(2027, 1, 1),
        date(2027, 2, 1),
    ]


def test_group_chain_walks_up_and_survives_cycles():
    assert group_chain("Gloirio Vintex", PARENTS) == [
        "Gloirio Vintex", "Gloirio",
    ]
    assert group_chain("A", {"A": "B", "B": "A"}) == ["A", "B"]
    assert group_chain(None, PARENTS) == []


def test_most_specific_cost_price_wins():
    rep = report(
        [line("Sheet"), line("Board"), line("Pipe", group="Trend")],
        costs=[
            cost(1, "pct_sales", 70),                       # default
            cost(2, "pct_sales", 60, group="Gloirio"),      # parent group
            cost(3, "per_unit", 40, item="Sheet"),          # item
        ],
    )
    sheet, board, pipe = (product(rep, n) for n in ("Sheet", "Board", "Pipe"))
    assert (sheet.cost_source, sheet.cogs) == ("item", 400)
    assert (board.cost_source, board.cogs) == ("category", 600)
    assert (pipe.cost_source, pipe.cogs) == ("default", 700)
    assert board.gross_profit == 400 and board.margin_pct == 40


def test_tally_rate_used_when_plausible():
    rep = report([line("Sheet")], tally={"Sheet": 55.0})
    p = product(rep, "Sheet")
    assert (p.cost_source, p.unit_cost, p.cogs) == ("tally", 55, 550)


def test_token_tally_rate_is_not_trusted():
    """Goods booked in at ₹1 against a ₹100 sale rate are not a real cost."""
    rep = report([line("Bond")], tally={"Bond": 1.0})
    p = product(rep, "Bond")
    assert p.cost_source == "missing"
    assert p.tally_rate == 1.0
    assert p.cogs is None and p.gross_profit is None and p.margin_pct is None


def test_uncosted_sales_stay_out_of_gross_profit():
    rep = report(
        [line("Costed"), line("Uncosted", amount=5000)],
        costs=[cost(1, "per_unit", 50, item="Costed")],
    )
    (m,) = rep.monthly
    assert m.sales == 6000
    assert m.costed_sales == 1000
    assert m.cogs == 500
    assert m.gross_profit == 500


def test_direct_costs_add_up_by_scope_and_basis():
    rep = report(
        [line("Sheet"), line("Pipe", group="Trend")],
        costs=[cost(1, "pct_sales", 50)],
        directs=[
            DirectCostSchema(id=1, name="Freight", basis="pct_sales", rate=2),
            DirectCostSchema(id=2, name="Packing", basis="per_unit", rate=1,
                             stock_group="Gloirio"),
            DirectCostSchema(id=3, name="Insurance", basis="pct_cost",
                             rate=10),
        ],
    )
    sheet, pipe = product(rep, "Sheet"), product(rep, "Pipe")
    # Sheet: freight 20 + packing 10 (Gloirio covers Gloirio Vintex) +
    # insurance 10% of 500 cost = 50
    assert sheet.direct_costs == 80
    assert sheet.gross_profit == 1000 - 500 - 80
    # Pipe is outside Gloirio: no packing
    assert pipe.direct_costs == 70
    assert rep.direct_cost_breakdown == {
        "Freight": 40, "Packing": 10, "Insurance": 100,
    }


def test_net_profit_takes_overheads_and_loan_interest():
    loan = LoanSchema(
        id=1, loan_name="CC", principal=1_200_000, annual_rate_pct=12,
        start_date=date(2026, 5, 20), end_date=None, monthly_interest=12000,
    )
    rep = report(
        [line("Sheet", month=APR), line("Sheet", month=JUN)],
        months=[APR, MAY, JUN],
        costs=[cost(1, "pct_sales", 50)],
        overheads=[
            OverheadSchema(id=1, month=MAY, cost_type="Rent", amount=3000),
            OverheadSchema(id=2, month=JUN, cost_type="Rent", amount=3000),
        ],
        loans=[loan],
    )
    apr, may, jun = rep.monthly
    assert (apr.loan_interest, apr.net_profit) == (0, 500)
    # A month with no sales still carries its costs; the loan counts from
    # the month it started.
    assert (may.sales, may.overheads, may.loan_interest) == (0, 3000, 12000)
    assert may.net_profit == -15000
    assert jun.net_profit == 500 - 3000 - 12000
    assert rep.overhead_breakdown == {"Rent": 6000}


def test_loan_ends_after_its_end_date():
    loan = LoanSchema(
        id=1, loan_name="Term", principal=600_000, annual_rate_pct=10,
        start_date=date(2025, 1, 1), end_date=date(2026, 4, 30),
        monthly_interest=5000,
    )
    rep = report([], months=[APR, MAY], loans=[loan])
    assert [m.loan_interest for m in rep.monthly] == [5000, 0]


def test_products_sorted_by_sales():
    rep = report([line("Small", amount=10), line("Big", amount=99)])
    assert [p.item for p in rep.products] == ["Big", "Small"]


@pytest.mark.parametrize("qty", [0.0])
def test_zero_qty_does_not_divide_by_zero(qty):
    rep = report([line("Odd", qty=qty)], costs=[cost(1, "pct_sales", 50)])
    p = product(rep, "Odd")
    assert p.unit_cost is None and p.cogs == 500


def test_pct_costs_charge_each_months_sales():
    pcts = [
        PctCostSchema(id=1, name="Rent", kind="overhead", pct=3),
        PctCostSchema(id=2, name="Finance cost", kind="interest", pct=1.5,
                      from_month=MAY),
        PctCostSchema(id=3, name="Old", kind="overhead", pct=50,
                      to_month=date(2026, 3, 1)),
    ]
    rep = report(
        [line("Sheet", month=APR, amount=1000),
         line("Sheet", month=MAY, amount=2000)],
        months=[APR, MAY],
        costs=[cost(1, "pct_sales", 50)],
        pcts=pcts,
    )
    apr, may = rep.monthly
    # Rent 3% both months; finance cost only from May; "Old" ended in March
    assert (apr.overheads, apr.loan_interest) == (30, 0)
    assert (may.overheads, may.loan_interest) == (60, 30)
    assert may.net_profit == 1000 - 60 - 30
    assert rep.overhead_breakdown == {"Rent": 90}


def test_pct_costs_use_all_sales_not_just_costed():
    rep = report(
        [line("Uncosted", amount=1000)],
        pcts=[PctCostSchema(id=1, name="Rent", kind="overhead", pct=10)],
    )
    (m,) = rep.monthly
    assert m.overheads == 100 and m.gross_profit == 0
