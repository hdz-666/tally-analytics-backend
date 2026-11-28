from datetime import date

MONTHLY_ROW = {
    "month": date(2024, 1, 1),
    "item": "Widget A",
    "stock_group": "Electronics",
    "sold_qty": 10.0,
    "sold_amount": 1000.0,
}

GROUP_ROW = {
    "month": date(2024, 1, 1),
    "stock_group": "Electronics",
    "sold_qty": 50.0,
    "sold_amount": 5000.0,
}

TOP_MOVER_ROW = {
    "item": "Widget A",
    "stock_group": "Electronics",
    "total_qty": 120.0,
    "total_amount": 12000.0,
    "months_active": 12,
}


# ── GET /api/sales/monthly ───────────────────────────────────────────────────

async def test_monthly_sales_empty(client, mock_conn):
    mock_conn.fetch.return_value = []
    response = await client.get("/api/sales/monthly")
    assert response.status_code == 200
    assert response.json() == []


async def test_monthly_sales_returns_data(client, mock_conn):
    mock_conn.fetch.return_value = [MONTHLY_ROW]
    response = await client.get("/api/sales/monthly")
    assert response.status_code == 200
    data = response.json()
    assert len(data) == 1
    assert data[0]["item"] == "Widget A"
    assert data[0]["sold_qty"] == 10.0
    assert data[0]["sold_amount"] == 1000.0


async def test_monthly_sales_with_item_filter(client, mock_conn):
    mock_conn.fetch.return_value = [MONTHLY_ROW]
    response = await client.get("/api/sales/monthly?item=Widget+A")
    assert response.status_code == 200
    assert len(response.json()) == 1


async def test_monthly_sales_with_date_range(client, mock_conn):
    mock_conn.fetch.return_value = [MONTHLY_ROW]
    response = await client.get(
        "/api/sales/monthly?from_date=2024-01-01&to_date=2024-12-31"
    )
    assert response.status_code == 200


async def test_monthly_sales_null_stock_group(client, mock_conn):
    row = {**MONTHLY_ROW, "stock_group": None}
    mock_conn.fetch.return_value = [row]
    response = await client.get("/api/sales/monthly")
    assert response.status_code == 200
    assert response.json()[0]["stock_group"] is None


# ── GET /api/sales/by-group ──────────────────────────────────────────────────

async def test_sales_by_group_empty(client, mock_conn):
    mock_conn.fetch.return_value = []
    assert (await client.get("/api/sales/by-group")).status_code == 200


async def test_sales_by_group_returns_data(client, mock_conn):
    mock_conn.fetch.return_value = [GROUP_ROW]
    data = (await client.get("/api/sales/by-group")).json()
    assert data[0]["stock_group"] == "Electronics"
    assert data[0]["sold_amount"] == 5000.0


async def test_sales_by_group_with_date_range(client, mock_conn):
    mock_conn.fetch.return_value = []
    response = await client.get(
        "/api/sales/by-group?from_date=2024-01-01&to_date=2024-06-30"
    )
    assert response.status_code == 200


# ── GET /api/sales/top-movers ────────────────────────────────────────────────

async def test_top_movers_default(client, mock_conn):
    mock_conn.fetch.return_value = [TOP_MOVER_ROW]
    data = (await client.get("/api/sales/top-movers")).json()
    assert data[0]["item"] == "Widget A"
    assert data[0]["months_active"] == 12


async def test_top_movers_custom_limit(client, mock_conn):
    mock_conn.fetch.return_value = []
    assert (await client.get("/api/sales/top-movers?limit=50")).status_code == 200


async def test_top_movers_with_all_filters(client, mock_conn):
    mock_conn.fetch.return_value = [TOP_MOVER_ROW]
    response = await client.get(
        "/api/sales/top-movers?limit=10&from_date=2024-01-01"
        "&to_date=2024-12-31&stock_group=Electronics"
    )
    assert response.status_code == 200


async def test_top_movers_limit_too_large_is_422(client):
    assert (await client.get("/api/sales/top-movers?limit=200")).status_code == 422


async def test_top_movers_limit_zero_is_422(client):
    assert (await client.get("/api/sales/top-movers?limit=0")).status_code == 422


# ── Auth ─────────────────────────────────────────────────────────────────────

async def test_monthly_sales_without_auth_is_403_or_401():
    """Accessing the endpoint without the dependency override should reject the request."""
    from httpx import AsyncClient, ASGITransport
    from app.main import app

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://testserver"
    ) as unauthenticated:
        response = await unauthenticated.get("/api/sales/monthly")
    assert response.status_code in (401, 403)


# ── ledger (party) filter ────────────────────────────────────────────────────

async def test_monthly_sales_by_party_uses_party_view(client, mock_conn):
    mock_conn.fetch.return_value = [MONTHLY_ROW]
    response = await client.get(
        "/api/sales/monthly?party=Jaina Foam&from_date=2026-04-01"
    )
    assert response.status_code == 200
    sql, *args = mock_conn.fetch.call_args.args
    assert "FROM v_sales_by_party" in sql
    assert "GROUP BY month, item, stock_group" in sql
    assert "party_name = $2" in sql
    assert args == [date(2026, 4, 1), "Jaina Foam"]


async def test_monthly_sales_without_party_unchanged(client, mock_conn):
    await client.get("/api/sales/monthly")
    sql = mock_conn.fetch.call_args.args[0]
    assert "FROM v_sales_monthly" in sql
    assert "party_name" not in sql


async def test_sales_by_group_by_party(client, mock_conn):
    mock_conn.fetch.return_value = [GROUP_ROW]
    response = await client.get("/api/sales/by-group?party=Jaina Foam")
    assert response.json()[0]["stock_group"] == "Electronics"
    sql, *args = mock_conn.fetch.call_args.args
    assert "FROM v_sales_by_party" in sql
    assert "'Uncategorised'" in sql
    assert args == ["Jaina Foam"]


LEDGER_ROW = {
    "party_name": "Jaina Foam",
    "sold_amount": 42000.0,
    "sold_qty": 310.0,
    "item_count": 12,
    "invoice_count": 4,
    "last_sale": date(2026, 11, 12),
}

INVOICE_LINE = {
    "voucher_id": "g-1",
    "sold_on": date(2026, 11, 12),
    "voucher_number": "TI/1042",
    "voucher_type": "Tax Invoice",
    "item": "ACRYLIC",
    "stock_group": "ACRYLIC",
    "qty": 10.0,
    "amount": 18900.0,
}


async def test_ledger_sales_with_filters(client, mock_conn):
    mock_conn.fetch.return_value = [LEDGER_ROW]
    response = await client.get(
        "/api/sales/ledgers?from_date=2026-04-01&to_date=2026-11-30"
        "&stock_group=Gloirio&stock_group=G-Kids"
    )
    assert response.json() == [{**LEDGER_ROW, "last_sale": "2026-11-12"}]
    sql, *args = mock_conn.fetch.call_args.args
    assert "GROUP BY v.party_name" in sql
    assert "v.date >= $1" in sql and "v.date <= $2" in sql
    assert "si.parent = ANY($3)" in sql
    assert args == [date(2026, 4, 1), date(2026, 11, 30), ["Gloirio", "G-Kids"]]


async def test_ledger_sales_unfiltered(client, mock_conn):
    await client.get("/api/sales/ledgers")
    sql, *args = mock_conn.fetch.call_args.args
    assert "ANY" not in sql and args == []


async def test_ledger_invoices(client, mock_conn):
    mock_conn.fetch.return_value = [INVOICE_LINE]
    response = await client.get(
        "/api/sales/ledgers/invoices", params={"party": "H/W Traders"}
    )
    assert response.json()[0]["amount"] == 18900.0
    sql, *args = mock_conn.fetch.call_args.args
    assert "v.party_name = $1" in sql
    assert args == ["H/W Traders"]


async def test_ledger_invoices_needs_party(client):
    response = await client.get("/api/sales/ledgers/invoices")
    assert response.status_code == 422
