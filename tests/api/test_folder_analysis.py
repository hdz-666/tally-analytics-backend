from datetime import date

SALES_ROW = {
    "party_name": "Ply Planet",
    "stock_group": "GLOIRIO IRIS 1",
    "sales": 1000.0,
    "returns": 150.0,
}
RATE_DIFF_ROW = {"party_name": "Ply Planet", "amount": 40.0}
FOLDER_ROW = {
    "retailer": "Ply Planet",
    "catalog_name": "Iris 1",
    "stock_group": "GLOIRIO IRIS 1",
    "folders": 2,
    "boxes": 1,
    "first_sent": date(2026, 4, 2),
    "last_sent": date(2026, 9, 9),
}
RETAILER_ROW = {"retailer": "Ply Planet", "location": "Indore", "records": 3}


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
            "COUNT(*) AS records": [RETAILER_ROW],
            "SELECT DISTINCT v.party_name": [{"party_name": "Ply Planet"}],
            "folder_party_matches": [],
        },
    )
    data = (await client.get("/api/folder-analysis")).json()
    assert data["sales"] == [{**SALES_ROW, "net_sales": 850.0}]
    assert data["rate_diffs"] == [RATE_DIFF_ROW]
    assert data["folders"][0]["first_sent"] == "2026-04-02"
    assert data["matches"] == [{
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


async def test_no_folder_records_skips_matching(client, mock_conn):
    await client.get("/api/folder-analysis")
    sqls = [_sql_of(c) for c in mock_conn.fetch.call_args_list]
    assert not any("folder_party_matches" in s for s in sqls)


async def test_confirm_match_replaces_earlier_confirmation(client, mock_conn):
    mock_conn.fetchval.return_value = True
    response = await client.put(
        "/api/folder-analysis/matches",
        json={"retailer": " Ply Planet ", "party_name": "PLY PLANET INDORE"},
    )
    assert response.status_code == 204
    delete, insert = mock_conn.execute.call_args_list
    assert "DELETE FROM public.folder_party_matches" in delete.args[0]
    assert delete.args[1:] == ("Ply Planet", "PLY PLANET INDORE")
    assert "'confirmed'" in insert.args[0]
    assert insert.args[1:3] == ("Ply Planet", "PLY PLANET INDORE")


async def test_confirm_unknown_party_is_422(client, mock_conn):
    mock_conn.fetchval.return_value = False
    response = await client.put(
        "/api/folder-analysis/matches",
        json={"retailer": "Ply Planet", "party_name": "Nobody"},
    )
    assert response.status_code == 422
    mock_conn.execute.assert_not_called()


async def test_reject_match(client, mock_conn):
    response = await client.post(
        "/api/folder-analysis/matches/reject",
        json={"retailer": "Ply Planet", "party_name": "PLY PLANET INDORE"},
    )
    assert response.status_code == 204
    sql = mock_conn.execute.call_args.args[0]
    assert "'rejected'" in sql and "ON CONFLICT" in sql


async def test_blank_names_are_422(client):
    response = await client.post(
        "/api/folder-analysis/matches/reject",
        json={"retailer": "  ", "party_name": "X"},
    )
    assert response.status_code == 422


async def test_reset_matches(client, mock_conn):
    response = await client.delete(
        "/api/folder-analysis/matches", params={"retailer": "Ply Planet"}
    )
    assert response.status_code == 204
    assert mock_conn.execute.call_args.args[1] == "Ply Planet"
