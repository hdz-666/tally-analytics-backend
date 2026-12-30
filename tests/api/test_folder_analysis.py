from datetime import date

SALES_ROW = {
    "party_name": "Ply Planet",
    "stock_group": "GLOIRIO IRIS 1",
    "sales": 1000.0,
    "returns": 150.0,
    "sales_qty": 10.0,
    "returns_qty": 2.0,
}
RATE_DIFF_ROW = {"party_name": "Ply Planet", "amount": 40.0}
FOLDER_ROW = {
    "dealer_id": 7,
    "catalog_name": "Iris 1",
    "stock_group": "GLOIRIO IRIS 1",
    "folders": 2,
    "boxes": 1,
    "first_sent": date(2026, 4, 2),
    "last_sent": date(2026, 9, 9),
}
DEALER_ROW = {
    "id": 7, "ref_id": "D0007", "name": "Ply Planet", "location": "Indore",
    "tally_party": None, "rejected_parties": [], "records": 3,
}


def _sql_of(call):
    return " ".join(call.args[0].split())


def route_fetch(mock_conn, **by_marker):
    """Answer each query by a phrase in its SQL; unknown queries get []."""
    async def fetch(sql, *args):
        flat = " ".join(sql.split())
        for marker, rows in by_marker.items():
            if marker in flat:
                return rows
        return []
    mock_conn.fetch.side_effect = fetch


async def test_report_shape_and_net_sales(client, mock_conn):
    route_fetch(
        mock_conn,
        **{
            "AS returns": [SALES_ROW],
            "parent = 'Sales Accounts'": [RATE_DIFF_ROW],
            "AS boxes": [FOLDER_ROW],
            "FROM public.dealers d": [DEALER_ROW],
            "Sundry Debtors": [{"name": "Ply Planet"}],
        },
    )
    data = (await client.get("/api/folder-analysis")).json()
    keys = ("party_name", "stock_group", "sales", "returns")
    amounts = {k: SALES_ROW[k] for k in keys}
    assert data["sales"] == [{**amounts, "net_sales": 850.0, "net_qty": 8.0}]
    assert data["rate_diffs"] == [RATE_DIFF_ROW]
    assert data["folders"][0]["first_sent"] == "2026-04-02"
    assert data["parties"] == ["Ply Planet"]
    assert data["matches"] == [{
        "dealer_id": 7, "ref_id": "D0007",
        "retailer": "Ply Planet", "location": "Indore", "records": 3,
        "party_name": "Ply Planet", "confidence": 100, "status": "exact",
        "rejected": [],
    }]


async def test_sales_net_out_credit_notes_and_merge_cash(client, mock_conn):
    await client.get("/api/folder-analysis")
    sales_sql = next(
        _sql_of(c) for c in mock_conn.fetch.call_args_list
        if "AS returns" in c.args[0]
    )
    assert "vt.parent IN ('Sales', 'Credit Note')" in sales_sql
    assert "tallydb.mst_stock_item si ON si.name = i.item" in sales_sql
    assert "'Cash / walk-in'" in sales_sql
    assert "IN ('', 'CASH')" in sales_sql


async def test_date_range_filters_sales_but_not_folders(client, mock_conn):
    await client.get(
        "/api/folder-analysis?from_date=2026-04-01&to_date=2027-03-31"
    )
    calls = mock_conn.fetch.call_args_list
    sales = next(c for c in calls if "AS returns" in c.args[0])
    folders = next(c for c in calls if "AS boxes" in c.args[0])
    assert list(sales.args[1:]) == [date(2026, 4, 1), date(2027, 3, 31)]
    assert "v.date >= $1" in sales.args[0]
    assert list(folders.args[1:]) == []
    assert "status <> 'queued'" in folders.args[0]


async def test_folders_are_grouped_by_dealer(client, mock_conn):
    await client.get("/api/folder-analysis")
    folders = next(
        _sql_of(c) for c in mock_conn.fetch.call_args_list
        if "AS boxes" in c.args[0]
    )
    assert "SELECT r.dealer_id" in folders
    assert "r.dealer_id IS NOT NULL" in folders


async def test_link_dealer(client, mock_conn):
    mock_conn.fetchval.return_value = True
    response = await client.put(
        "/api/folder-analysis/dealers/7/link",
        json={"party_name": " PLY PLANET INDORE "},
    )
    assert response.status_code == 204
    call = mock_conn.execute.call_args
    assert "SET tally_party = $2" in call.args[0]
    assert "array_remove(rejected_parties, $2)" in call.args[0]
    assert call.args[1:3] == (7, "PLY PLANET INDORE")


async def test_link_to_unknown_ledger_is_422(client, mock_conn):
    # The dealer exists; the ledger doesn't.
    mock_conn.fetchval.side_effect = [True, False]
    response = await client.put(
        "/api/folder-analysis/dealers/7/link", json={"party_name": "Nobody"}
    )
    assert response.status_code == 422
    mock_conn.execute.assert_not_called()


async def test_unknown_dealer_is_404(client, mock_conn):
    mock_conn.fetchval.return_value = False
    for method, path, body in [
        ("PUT", "/api/folder-analysis/dealers/99/link", {"party_name": "X"}),
        ("POST", "/api/folder-analysis/dealers/99/reject", {"party_name": "X"}),
        ("DELETE", "/api/folder-analysis/dealers/99/link", None),
    ]:
        response = await client.request(method, path, json=body)
        assert response.status_code == 404
    mock_conn.execute.assert_not_called()


async def test_reject_party_unlinks_and_remembers(client, mock_conn):
    mock_conn.fetchval.return_value = True
    response = await client.post(
        "/api/folder-analysis/dealers/7/reject",
        json={"party_name": "PLY PLANET INDORE"},
    )
    assert response.status_code == 204
    call = mock_conn.execute.call_args
    assert "array_append(rejected_parties, $2)" in call.args[0]
    assert "tally_party = NULLIF(tally_party, $2)" in call.args[0]
    assert call.args[1:] == (7, "PLY PLANET INDORE")


async def test_blank_party_is_422(client, mock_conn):
    mock_conn.fetchval.return_value = True
    response = await client.post(
        "/api/folder-analysis/dealers/7/reject", json={"party_name": "  "}
    )
    assert response.status_code == 422


async def test_reset_dealer(client, mock_conn):
    mock_conn.fetchval.return_value = True
    response = await client.delete("/api/folder-analysis/dealers/7/link")
    assert response.status_code == 204
    call = mock_conn.execute.call_args
    assert "tally_party = NULL, rejected_parties = '{}'" in call.args[0]
    assert call.args[1] == 7
