"""The qty_unit switch: only that alternate unit's items, quantity converted."""

from app.repositories.qty_units import line_unit, view_source


def test_without_a_unit_queries_are_unchanged():
    args: list = []
    assert view_source("v_sales_monthly", args, None) == "v_sales_monthly"
    assert line_unit(args, None) == ("", "")
    assert args == []


def test_view_source_converts_and_keeps_only_that_unit():
    args: list = ["x"]
    src = view_source("public.v_sales_by_area", args, "KG")
    assert args == ["x", "KG"]
    assert "s.sold_qty * u.conversion AS sold_qty" in src
    # Units come from the view that merges item_unit_map with Tally.
    assert "JOIN public.v_item_alt_unit u" in src
    assert "u.alt_uom = $2" in src
    # The other columns pass through, so the outer query is unchanged.
    assert "s.pincode" in src and "s.sold_amount" in src


async def test_monthly_sales_in_alt_unit(client, mock_conn):
    mock_conn.fetch.return_value = []
    await client.get("/api/sales/monthly?qty_unit=KG")
    sql, *args = mock_conn.fetch.call_args.args
    assert "sold_qty * u.conversion" in sql
    assert args == ["KG"]


async def test_sales_by_group_in_alt_unit_uses_item_level_view(
    client, mock_conn
):
    mock_conn.fetch.return_value = []
    await client.get("/api/sales/by-group?qty_unit=Mtr")
    sql, *args = mock_conn.fetch.call_args.args
    assert "v_sales_by_group" not in sql  # it has no item to convert
    assert "FROM v_sales_monthly s" in sql
    assert args == ["Mtr"]


async def test_ledger_sales_in_alt_unit(client, mock_conn):
    mock_conn.fetch.return_value = []
    await client.get("/api/sales/ledgers?qty_unit=KG")
    sql, *args = mock_conn.fetch.call_args.args
    assert "SUM(ABS(i.quantity) * (SELECT u.conversion" in sql
    assert "FROM public.v_item_alt_unit WHERE alt_uom = $1" in sql
    assert args == ["KG"]


async def test_area_sales_in_alt_unit(client, mock_conn):
    mock_conn.fetch.return_value = []
    await client.get("/api/sales/by-area?qty_unit=KG&from_date=2026-04-01")
    sql, *args = mock_conn.fetch.call_args.args
    assert "u.alt_uom = $2" in sql
    assert args[-1] == "KG"


async def test_purchases_in_alt_unit(client, mock_conn):
    mock_conn.fetch.return_value = []
    await client.get("/api/purchases/items?qty_unit=KG")
    sql, *args = mock_conn.fetch.call_args.args
    assert "SUM(i.quantity * (SELECT u.conversion" in sql
    assert args == ["KG"]


async def test_lists_alt_units(client, mock_conn):
    mock_conn.fetch.return_value = [
        {"uom": "KG", "items": 10},
        {"uom": "Mtr", "items": 3},
    ]
    data = (await client.get("/api/stock/units")).json()
    assert data == [{"uom": "KG", "items": 10}, {"uom": "Mtr", "items": 3}]
