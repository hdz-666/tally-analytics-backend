from datetime import date

import asyncpg

LOAN_ROW = {
    "id": 1,
    "loan_name": "CC limit",
    "principal": 5_000_000,
    "annual_rate_pct": 11.0,
    "start_date": date(2026, 4, 1),
    "end_date": None,
    "notes": None,
}

COST_ROW = {
    "id": 3,
    "item": None,
    "stock_group": "Gloirio",
    "basis": "pct_sales",
    "value": 60,
    "notes": None,
}

DIRECT_ROW = {
    "id": 4,
    "name": "Freight",
    "basis": "pct_sales",
    "rate": 2,
    "stock_group": None,
    "notes": None,
}


# ── report ───────────────────────────────────────────────────────────────────

async def test_report_combines_sales_costs_and_settings(client, mock_conn):
    sales = [
        {"month": date(2026, 4, 1), "item": "Sheet",
         "stock_group": "Gloirio", "qty": 10, "amount": 1000},
    ]
    # Called in order: sales lines, tally costs, group parents,
    # cost prices, direct costs, % costs, overheads, loans.
    mock_conn.fetch.side_effect = [
        sales,
        [{"item": "Sheet", "unit_cost": 30}],
        [{"name": "Gloirio", "parent": None}],
        [COST_ROW],
        [DIRECT_ROW],
        [{"id": 1, "name": "Commission", "kind": "overhead", "pct": 1,
          "from_month": None, "to_month": None, "notes": None}],
        [{"id": 1, "month": date(2026, 5, 1), "cost_type": "Rent",
          "amount": 100, "notes": None}],
        [LOAN_ROW],
    ]
    response = await client.get(
        "/api/profit/report?from_date=2026-04-01&to_date=2026-05-31"
    )
    assert response.status_code == 200, response.text
    body = response.json()
    (p,) = body["products"]
    assert p["cost_source"] == "category"  # the rule beats Tally's ₹30
    assert p["cogs"] == 600 and p["direct_costs"] == 20
    assert p["gross_profit"] == 380
    apr, may = body["monthly"]
    assert apr["month"] == "2026-04-01" and apr["gross_profit"] == 380
    assert apr["overheads"] == 10  # 1% commission on ₹1,000 sales
    assert may["sales"] == 0 and may["overheads"] == 100
    assert may["loan_interest"] == round(5_000_000 * 11 / 1200, 2)
    assert body["direct_cost_breakdown"] == {"Freight": 20}


async def test_report_filters_categories(client, mock_conn):
    await client.get(
        "/api/profit/report?from_date=2026-04-01&stock_group=Gloirio"
    )
    sqls = [c.args[0] for c in mock_conn.fetch.call_args_list]
    sales_call = mock_conn.fetch.call_args_list[0]
    assert "si.parent = ANY($2)" in sales_call.args[0]
    assert sales_call.args[1:] == (date(2026, 4, 1), ["Gloirio"])
    # Company-wide fixed overheads and loans stay out of a category view;
    # % of sales costs still apply.
    assert any("pct_costs" in q for q in sqls)
    assert not any("manual_costs" in q or "loan_config" in q for q in sqls)


# ── loans ────────────────────────────────────────────────────────────────────

async def test_create_loan_stores_monthly_and_annual_rate(client, mock_conn):
    mock_conn.fetchrow.return_value = LOAN_ROW
    response = await client.post("/api/profit/loans", json={
        "loan_name": "CC limit", "principal": 5_000_000,
        "annual_rate_pct": 11, "start_date": "2026-04-01",
    })
    assert response.status_code == 201, response.text
    assert response.json()["monthly_interest"] == 45833.33
    args = mock_conn.fetchrow.call_args.args
    assert args[3] == 11 / 12 and args[4] == 11


async def test_loan_end_before_start_is_422(client):
    response = await client.post("/api/profit/loans", json={
        "loan_name": "X", "principal": 1, "annual_rate_pct": 1,
        "start_date": "2026-04-01", "end_date": "2026-03-01",
    })
    assert response.status_code == 422


async def test_update_missing_loan_is_404(client, mock_conn):
    mock_conn.fetchrow.return_value = None
    response = await client.put("/api/profit/loans/9", json={
        "loan_name": "X", "principal": 1, "annual_rate_pct": 1,
        "start_date": "2026-04-01",
    })
    assert response.status_code == 404


async def test_delete_loan(client, mock_conn):
    mock_conn.fetchval.return_value = 1
    assert (await client.delete("/api/profit/loans/1")).status_code == 204
    mock_conn.fetchval.return_value = None
    assert (await client.delete("/api/profit/loans/1")).status_code == 404


# ── overheads ────────────────────────────────────────────────────────────────

async def test_add_overhead_fills_every_month(client, mock_conn):
    mock_conn.fetchrow.side_effect = lambda sql, m, t, a, n: {
        "id": m.month, "month": m, "cost_type": t, "amount": a, "notes": n,
    }
    response = await client.post("/api/profit/overheads", json={
        "cost_type": "Rent", "amount": 50000,
        "from_month": "2026-11-10", "to_month": "2027-01-05",
    })
    assert response.status_code == 201, response.text
    assert [r["month"] for r in response.json()] == [
        "2026-11-01", "2026-12-01", "2027-01-01",
    ]
    assert "ON CONFLICT (period, cost_type)" in (
        mock_conn.fetchrow.call_args.args[0]
    )


async def test_overhead_range_backwards_is_422(client):
    response = await client.post("/api/profit/overheads", json={
        "cost_type": "Rent", "amount": 1,
        "from_month": "2026-11-01", "to_month": "2026-10-01",
    })
    assert response.status_code == 422


async def test_rename_overhead_onto_existing_type_is_400(client, mock_conn):
    mock_conn.fetchrow.side_effect = asyncpg.UniqueViolationError("dup")
    response = await client.put(
        "/api/profit/overheads/1", json={"cost_type": "Rent", "amount": 1}
    )
    assert response.status_code == 400
    assert "Rent" in response.json()["detail"]


# ── cost prices ──────────────────────────────────────────────────────────────

async def test_create_cost_price(client, mock_conn):
    mock_conn.fetchrow.return_value = COST_ROW
    response = await client.post("/api/profit/cost-prices", json={
        "stock_group": "Gloirio", "basis": "pct_sales", "value": 60,
    })
    assert response.status_code == 201, response.text
    assert response.json()["stock_group"] == "Gloirio"


async def test_duplicate_cost_price_is_400(client, mock_conn):
    mock_conn.fetchrow.side_effect = asyncpg.UniqueViolationError("dup")
    response = await client.post("/api/profit/cost-prices", json={
        "basis": "pct_sales", "value": 60,
    })
    assert response.status_code == 400


async def test_per_unit_cost_needs_an_item(client):
    response = await client.post("/api/profit/cost-prices", json={
        "stock_group": "Gloirio", "basis": "per_unit", "value": 60,
    })
    assert response.status_code == 422


async def test_cost_price_item_and_group_is_422(client):
    response = await client.post("/api/profit/cost-prices", json={
        "item": "Sheet", "stock_group": "Gloirio",
        "basis": "pct_sales", "value": 60,
    })
    assert response.status_code == 422


# ── direct costs ─────────────────────────────────────────────────────────────

async def test_create_direct_cost(client, mock_conn):
    mock_conn.fetchrow.return_value = DIRECT_ROW
    response = await client.post("/api/profit/direct-costs", json={
        "name": "Freight", "basis": "pct_sales", "rate": 2,
        "stock_group": "  ",
    })
    assert response.status_code == 201, response.text
    # Blank category = every product
    assert mock_conn.fetchrow.call_args.args[4] is None


async def test_direct_cost_unknown_basis_is_422(client):
    response = await client.post("/api/profit/direct-costs", json={
        "name": "Freight", "basis": "per_km", "rate": 2,
    })
    assert response.status_code == 422


# ── % of sales costs ─────────────────────────────────────────────────────────

async def test_create_pct_cost(client, mock_conn):
    mock_conn.fetchrow.return_value = {
        "id": 1, "name": "Finance cost", "kind": "interest", "pct": 1.5,
        "from_month": date(2026, 4, 1), "to_month": None, "notes": None,
    }
    response = await client.post("/api/profit/pct-costs", json={
        "name": "Finance cost", "kind": "interest", "pct": 1.5,
        "from_month": "2026-04-15",
    })
    assert response.status_code == 201, response.text
    args = mock_conn.fetchrow.call_args.args
    assert args[1:4] == ("Finance cost", "interest", 1.5)
    assert args[4] == date(2026, 4, 1)  # snapped to the month


async def test_pct_cost_over_100_is_422(client):
    response = await client.post("/api/profit/pct-costs", json={
        "name": "Rent", "kind": "overhead", "pct": 120,
    })
    assert response.status_code == 422


async def test_pct_cost_unknown_kind_is_422(client):
    response = await client.post("/api/profit/pct-costs", json={
        "name": "Rent", "kind": "tax", "pct": 1,
    })
    assert response.status_code == 422
