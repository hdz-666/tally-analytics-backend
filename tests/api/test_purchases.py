from datetime import date

PURCHASE_ROW = {
    "stock_group": "Electronics",
    "month": date(2024, 1, 1),
    "purchased_qty": 200.0,
    "purchased_amount": 20000.0,
}

SUPPLIER_ROW = {
    "party_name": "Acme Supplies",
    "purchased_amount": 50000.0,
    "purchased_qty": 120.0,
    "item_count": 4,
    "invoice_count": 3,
    "last_purchase": date(2024, 3, 2),
}

ITEM_ROW = {
    "item": "Widget",
    "stock_group": "Electronics",
    "purchased_qty": 10.0,
    "purchased_amount": 1000.0,
    "avg_rate": 100.0,
    "invoice_count": 2,
    "last_purchase": date(2024, 3, 2),
}


def last_query(mock_conn):
    call = mock_conn.fetch.call_args
    return call.args[0], list(call.args[1:])


# ── GET /api/purchases/by-group ──────────────────────────────────────────────

async def test_purchases_by_group_empty(client, mock_conn):
    mock_conn.fetch.return_value = []
    response = await client.get("/api/purchases/by-group")
    assert response.status_code == 200
    assert response.json() == []


async def test_purchases_by_group_returns_data(client, mock_conn):
    mock_conn.fetch.return_value = [PURCHASE_ROW]
    data = (await client.get("/api/purchases/by-group")).json()
    assert data == [{**PURCHASE_ROW, "month": "2024-01-01"}]


async def test_purchases_read_vouchers_live(client, mock_conn):
    """No materialized view: purchases are current right after a sync."""
    await client.get("/api/purchases/by-group")
    sql, _ = last_query(mock_conn)
    assert "tallydb.trn_inventory" in sql
    assert "parent = 'Purchase'" in sql
    assert "i.quantity > 0" in sql


async def test_purchases_date_and_category_filters(client, mock_conn):
    await client.get(
        "/api/purchases/by-group?from_date=2024-01-01&to_date=2024-06-30"
        "&stock_group=Gloirio&stock_group=Gloirio Vintex"
    )
    sql, args = last_query(mock_conn)
    assert args == [
        date(2024, 1, 1), date(2024, 6, 30), ["Gloirio", "Gloirio Vintex"]
    ]
    assert "v.date >= $1" in sql and "v.date <= $2" in sql
    assert "si.parent = ANY($3)" in sql


async def test_purchases_invalid_from_date_is_422(client):
    response = await client.get("/api/purchases/by-group?from_date=not-a-date")
    assert response.status_code == 422


# ── suppliers / items ────────────────────────────────────────────────────────

async def test_purchases_by_supplier(client, mock_conn):
    mock_conn.fetch.return_value = [SUPPLIER_ROW]
    response = await client.get("/api/purchases/suppliers?from_date=2024-01-01")
    assert response.status_code == 200
    assert response.json()[0]["party_name"] == "Acme Supplies"
    sql, args = last_query(mock_conn)
    assert "GROUP BY 1" in sql
    assert args == [date(2024, 1, 1)]


async def test_purchases_by_item(client, mock_conn):
    mock_conn.fetch.return_value = [ITEM_ROW, {**ITEM_ROW, "item": "Gadget",
                                               "stock_group": None,
                                               "avg_rate": None}]
    data = (await client.get("/api/purchases/items")).json()
    assert [r["item"] for r in data] == ["Widget", "Gadget"]
    assert data[0]["avg_rate"] == 100.0
    assert data[1]["stock_group"] is None
