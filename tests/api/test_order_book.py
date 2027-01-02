from datetime import date, datetime, timezone

import asyncpg
import pytest

from app.core.auth import ACCOUNTANT, COMPANY_EXEC, EXECUTIVE, Principal

CREATED = datetime(2026, 10, 1, tzinfo=timezone.utc)

CATALOG = {
    "id": 1, "name": "Zurich Season 8", "stock_group": "Gloirio",
    "folder_stock": 50, "box_stock": None,
    "version_from": 2026, "version_to": 2027,
}
CATALOG_BODY = {k: v for k, v in CATALOG.items() if k != "id"}

RECORD_BODY = {
    "sent_on": "2026-10-05", "catalog_id": 1, "retailer": "Jaina Foam",
    "location": "Aaron", "type": "folder", "qty": 3,
}

RECORD_ROW = {
    "id": 7, "sent_on": date(2026, 10, 5), "ordered_on": None,
    "catalog_id": 1, "slip_printed_at": None,
    "retailer": "Jaina Foam", "location": "Aaron", "type": "folder",
    "qty": 3, "returned_qty": 0, "status": "sent", "presence": "unknown",
    "presence_checked_on": None, "notes": None, "created_at": CREATED,
    "catalog_name": "Zurich Season 8", "stock_group": "Gloirio",
    "created_by": "a@x.com",
}


def company_exec(groups=("Gloirio",)):
    return Principal(
        id="test-user-id", email="ce@x.com", role=COMPANY_EXEC,
        categories=groups, allowed_groups=groups,
    )


# ── catalogs ─────────────────────────────────────────────────────────────────

async def test_company_exec_catalogs_are_scoped(
    client, mock_conn, as_principal
):
    as_principal(company_exec())
    mock_conn.fetch.return_value = [CATALOG]
    assert (await client.get("/api/order-book/catalogs")).json() == [CATALOG]
    sql, *args = mock_conn.fetch.call_args.args
    assert "stock_group = ANY($1)" in sql
    assert args == [["Gloirio"]]


async def test_staff_catalogs_are_unscoped(client, mock_conn, as_principal):
    as_principal(Principal(id="u", email=None, role=EXECUTIVE))
    await client.get("/api/order-book/catalogs")
    sql, *args = mock_conn.fetch.call_args.args
    assert "ANY" not in sql and args == []


async def test_create_catalog(client, mock_conn):
    mock_conn.fetchrow.return_value = CATALOG
    response = await client.post("/api/order-book/catalogs", json=CATALOG_BODY)
    assert response.status_code == 201


async def test_catalog_stock_may_be_negative_or_untracked(client, mock_conn):
    mock_conn.fetchrow.return_value = {
        **CATALOG, "folder_stock": -2, "box_stock": None,
    }
    body = {**CATALOG_BODY, "folder_stock": -2, "box_stock": None}
    response = await client.post("/api/order-book/catalogs", json=body)
    assert response.status_code == 201


async def test_duplicate_catalog_name_is_400(client, mock_conn):
    mock_conn.fetchrow.side_effect = asyncpg.UniqueViolationError("dup")
    response = await client.post("/api/order-book/catalogs", json=CATALOG_BODY)
    assert response.status_code == 400
    assert "already exists" in response.json()["detail"]


async def test_catalog_years_must_be_ordered(client):
    body = {**CATALOG_BODY, "version_from": 2027, "version_to": 2026}
    response = await client.post("/api/order-book/catalogs", json=body)
    assert response.status_code == 422


async def test_accountant_can_modify_catalog(client, mock_conn, as_principal):
    as_principal(Principal(id="u", email=None, role=ACCOUNTANT))
    mock_conn.fetchrow.return_value = CATALOG
    response = await client.put("/api/order-book/catalogs/1", json=CATALOG_BODY)
    assert response.status_code == 200


async def test_modify_missing_catalog_is_404(client, mock_conn):
    mock_conn.fetchrow.return_value = None
    response = await client.put("/api/order-book/catalogs/9", json=CATALOG_BODY)
    assert response.status_code == 404


async def test_delete_catalog_with_records_is_400(client, mock_conn):
    mock_conn.execute.side_effect = asyncpg.ForeignKeyViolationError("fk")
    response = await client.delete("/api/order-book/catalogs/1")
    assert response.status_code == 400


# ── records: validation ──────────────────────────────────────────────────────

@pytest.mark.parametrize("patch", [
    {"qty": 0},
    {"retailer": ""},
    {"type": "envelope"},
    {"returned_qty": 4},
    {"presence": "alive"},
    {"status": "lost"},
])
async def test_invalid_records_are_422(client, patch):
    response = await client.post(
        "/api/order-book/records", json={**RECORD_BODY, **patch}
    )
    assert response.status_code == 422


# ── records: create / update / delete and stock ──────────────────────────────

async def test_create_record_takes_stock(client, mock_conn):
    # catalog lookup, stock UPDATE (stays positive)
    mock_conn.fetchrow.side_effect = [
        {"stock_group": "Gloirio"},
        {"name": "Zurich Season 8", "stock": 47},
        None,  # no dealer yet
    ]
    mock_conn.fetchval.return_value = 7
    mock_conn.fetch.return_value = [RECORD_ROW]
    response = await client.post("/api/order-book/records", json=RECORD_BODY)
    assert response.status_code == 201
    assert response.json() == {
        "record": {**RECORD_ROW, "sent_on": "2026-10-05",
                   "created_at": "2026-10-01T00:00:00Z"},
        "warnings": [],
    }
    stock_sql, *stock_args = mock_conn.fetchrow.call_args_list[1].args
    assert "folder_stock = folder_stock - $2" in stock_sql
    assert stock_args == [1, 3]


async def test_bulk_create_saves_every_line(client, mock_conn):
    mock_conn.fetchrow.side_effect = [
        {"stock_group": "Gloirio"},                  # one catalog, checked once
        {"id": 4, "tally_party": None},              # dealer, line 1
        {"id": 4, "tally_party": None},              # dealer, line 2
    ]
    mock_conn.fetchval.return_value = 7
    line = {**RECORD_BODY, "status": "queued"}
    response = await client.post(
        "/api/order-book/records/bulk",
        json={"records": [line, {**line, "type": "box", "qty": 1}]},
    )
    assert response.status_code == 201
    assert response.json() == {"created": 2, "warnings": []}
    inserts = [
        c.args for c in mock_conn.fetchval.call_args_list
        if "INSERT INTO public.catalog_records" in c.args[0]
    ]
    assert [(a[6], a[7]) for a in inserts] == [("folder", 3), ("box", 1)]


async def test_bulk_create_checks_every_catalog(
    client, mock_conn, as_principal
):
    as_principal(company_exec())
    groups = {1: "Gloirio", 2: "Other"}

    async def fetchrow(sql, catalog_id, *_):
        return {"stock_group": groups[catalog_id]}

    mock_conn.fetchrow.side_effect = fetchrow
    response = await client.post(
        "/api/order-book/records/bulk",
        json={"records": [RECORD_BODY, {**RECORD_BODY, "catalog_id": 2}]},
    )
    assert response.status_code == 403
    mock_conn.fetchval.assert_not_called()


async def test_bulk_create_needs_a_record(client):
    response = await client.post(
        "/api/order-book/records/bulk", json={"records": []}
    )
    assert response.status_code == 422


async def test_negative_stock_saves_with_warning(client, mock_conn):
    mock_conn.fetchrow.side_effect = [
        {"stock_group": "Gloirio"},
        {"name": "Zurich Season 8", "stock": -2},
        None,  # no dealer yet
    ]
    mock_conn.fetchval.return_value = 7
    mock_conn.fetch.return_value = [RECORD_ROW]
    response = await client.post("/api/order-book/records", json=RECORD_BODY)
    assert response.status_code == 201
    [warning] = response.json()["warnings"]
    assert warning.startswith("Zurich Season 8 folder stock is now -2")


async def test_untracked_stock_saves_without_warning(client, mock_conn):
    # UPDATE ... WHERE stock IS NOT NULL matches nothing → None
    mock_conn.fetchrow.side_effect = [{"stock_group": "Gloirio"}, None, None]
    mock_conn.fetchval.return_value = 7
    mock_conn.fetch.return_value = [RECORD_ROW]
    response = await client.post("/api/order-book/records", json=RECORD_BODY)
    assert response.json()["warnings"] == []


async def test_returned_copies_are_not_taken_from_stock(client, mock_conn):
    mock_conn.fetchrow.side_effect = [
        {"stock_group": "Gloirio"}, {"name": "Z", "stock": 10},
        None,  # no dealer yet
    ]
    mock_conn.fetchval.return_value = 7
    mock_conn.fetch.return_value = [RECORD_ROW]
    await client.post(
        "/api/order-book/records", json={**RECORD_BODY, "returned_qty": 1}
    )
    assert mock_conn.fetchrow.call_args_list[1].args[1:] == (1, 2)


async def test_update_record_puts_old_copies_back_first(client, mock_conn):
    mock_conn.fetchrow.side_effect = [
        {"stock_group": "Gloirio"},                  # record scope
        {"stock_group": "Gloirio"},                  # catalog scope
        {"catalog_id": 2, "type": "box", "qty": 5,
         "returned_qty": 1, "status": "sent"},       # old record
        {"name": "Old", "stock": 9},                 # return 4 boxes
        {"name": "Zurich Season 8", "stock": 47},    # take 3 folders
        {"id": 4, "tally_party": None},              # existing dealer
    ]
    mock_conn.fetch.return_value = [RECORD_ROW]
    response = await client.put("/api/order-book/records/7", json=RECORD_BODY)
    assert response.status_code == 200
    calls = mock_conn.fetchrow.call_args_list
    assert "box_stock" in calls[3].args[0] and calls[3].args[1:] == (2, -4)
    assert "folder_stock" in calls[4].args[0] and calls[4].args[1:] == (1, 3)


async def test_delete_record_returns_copies(client, mock_conn):
    mock_conn.fetchrow.side_effect = [
        {"stock_group": "Gloirio"},
        {"catalog_id": 1, "type": "folder", "qty": 3, "returned_qty": 0,
         "status": "sent"},
        {"name": "Z", "stock": 50},
    ]
    response = await client.delete("/api/order-book/records/7")
    assert response.status_code == 204
    assert mock_conn.fetchrow.call_args_list[2].args[1:] == (1, -3)


async def test_unknown_catalog_is_400(client, mock_conn):
    mock_conn.fetchrow.return_value = None
    response = await client.post("/api/order-book/records", json=RECORD_BODY)
    assert response.status_code == 400


async def test_update_missing_record_is_404(client, mock_conn):
    mock_conn.fetchrow.return_value = None
    response = await client.put("/api/order-book/records/9", json=RECORD_BODY)
    assert response.status_code == 404


async def test_set_presence_defaults_to_today(client, mock_conn):
    mock_conn.fetchrow.return_value = {"stock_group": "Gloirio"}
    response = await client.patch(
        "/api/order-book/records/7/presence", json={"presence": "missing"}
    )
    assert response.status_code == 204
    assert mock_conn.execute.call_args.args[1:] == (
        7, "missing", date.today()
    )


# ── records: company exec scope ──────────────────────────────────────────────

async def test_company_exec_records_are_scoped(
    client, mock_conn, as_principal
):
    as_principal(company_exec())
    await client.get("/api/order-book/records")
    sql, *args = mock_conn.fetch.call_args.args
    assert "c.stock_group = ANY($1)" in sql
    assert args == [["Gloirio"]]


async def test_company_exec_cannot_log_other_brands(
    client, mock_conn, as_principal
):
    as_principal(company_exec())
    mock_conn.fetchrow.return_value = {"stock_group": "Trend"}
    response = await client.post("/api/order-book/records", json=RECORD_BODY)
    assert response.status_code == 403


@pytest.mark.parametrize("group", ["Trend", None])
async def test_company_exec_cannot_touch_out_of_scope_records(
    client, mock_conn, as_principal, group
):
    """Other brands' records and unassigned catalogs look like 404s."""
    as_principal(company_exec())
    mock_conn.fetchrow.return_value = {"stock_group": group}
    assert (await client.delete("/api/order-book/records/7")).status_code == 404
    response = await client.patch(
        "/api/order-book/records/7/presence", json={"presence": "present"}
    )
    assert response.status_code == 404


@pytest.mark.parametrize("role", [EXECUTIVE, COMPANY_EXEC])
async def test_clients_include_location_and_scope(
    client, mock_conn, as_principal, role
):
    as_principal(
        company_exec() if role == COMPANY_EXEC
        else Principal(id="u", email=None, role=role)
    )
    mock_conn.fetch.return_value = [{"name": "Acme", "location": "Indore"}]
    data = (await client.get("/api/order-book/clients")).json()
    assert data == [{"name": "Acme", "location": "Indore"}]
    args = mock_conn.fetch.call_args.args
    assert args[1:] == ((["Gloirio"],) if role == COMPANY_EXEC else ())


# ── dispatch queue ───────────────────────────────────────────────────────────

QUEUED_BODY = {**RECORD_BODY, "status": "queued", "sent_on": None}
QUEUED_ROW = {**RECORD_ROW, "status": "queued", "sent_on": None,
              "ordered_on": date(2026, 12, 1)}


async def test_queued_order_takes_no_stock(client, mock_conn):
    mock_conn.fetchrow.side_effect = [{"stock_group": "Gloirio"}, None]
    mock_conn.fetchval.return_value = 7
    mock_conn.fetch.return_value = [QUEUED_ROW]
    response = await client.post("/api/order-book/records", json=QUEUED_BODY)
    assert response.status_code == 201, response.text
    assert response.json()["record"]["status"] == "queued"
    # Catalog scope and dealer lookups only: no stock UPDATE when queued.
    assert mock_conn.fetchrow.call_count == 2
    insert_args = mock_conn.fetchval.call_args.args
    assert insert_args[1] is None            # sent_on
    assert insert_args[2] == date.today()    # ordered_on defaults to today


async def test_dispatched_record_needs_a_sent_date(client):
    body = {**RECORD_BODY, "sent_on": None}
    response = await client.post("/api/order-book/records", json=body)
    assert response.status_code == 422
    assert "Date sent is required" in response.text


async def test_queued_order_cannot_have_returns(client):
    body = {**QUEUED_BODY, "returned_qty": 1}
    response = await client.post("/api/order-book/records", json=body)
    assert response.status_code == 422


async def test_sending_a_queued_order_by_edit_takes_stock(client, mock_conn):
    mock_conn.fetchrow.side_effect = [
        {"stock_group": "Gloirio"},                  # record scope
        {"stock_group": "Gloirio"},                  # catalog scope
        {"catalog_id": 1, "type": "folder", "qty": 3,
         "returned_qty": 0, "status": "queued"},     # old: queued
        {"name": "Zurich Season 8", "stock": 47},    # take 3 folders
        {"id": 4, "tally_party": None},              # existing dealer
    ]
    mock_conn.fetch.return_value = [RECORD_ROW]
    response = await client.put("/api/order-book/records/7", json=RECORD_BODY)
    assert response.status_code == 200, response.text
    calls = mock_conn.fetchrow.call_args_list
    # Nothing put back for the queued order; 3 taken for the sent one.
    assert len(calls) == 5  # the last is the dealer lookup
    assert calls[3].args[1:] == (1, 3)


async def test_dispatch_marks_queued_orders_sent(client, mock_conn):
    mock_conn.fetch.side_effect = [
        [{"id": 7, "stock_group": "Gloirio"},
         {"id": 8, "stock_group": "Gloirio"},
         {"id": 9, "stock_group": "Gloirio"}],     # scope check
        [{"id": 7, "catalog_id": 1, "type": "folder", "qty": 3},
         {"id": 8, "catalog_id": 1, "type": "box", "qty": 1}],  # 9 not queued
    ]
    mock_conn.fetchrow.side_effect = [
        {"name": "Zurich Season 8", "stock": 47},
        {"name": "Zurich Season 8", "stock": -1},
    ]
    response = await client.post(
        "/api/order-book/records/dispatch",
        json={"ids": [7, 8, 9], "sent_on": "2026-12-08"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["dispatched"], body["skipped"]) == (2, 1)
    [warning] = body["warnings"]
    assert "box stock is now -1" in warning
    update_sql, ids, sent_on = mock_conn.execute.call_args.args
    assert "status = 'sent'" in update_sql
    assert ids == [7, 8] and sent_on == date(2026, 12, 8)


async def test_dispatch_defaults_to_today(client, mock_conn):
    mock_conn.fetch.side_effect = [
        [{"id": 7, "stock_group": "Gloirio"}],
        [{"id": 7, "catalog_id": 1, "type": "folder", "qty": 3}],
    ]
    mock_conn.fetchrow.return_value = {"name": "Z", "stock": 10}
    response = await client.post(
        "/api/order-book/records/dispatch", json={"ids": [7]}
    )
    assert response.status_code == 200
    assert mock_conn.execute.call_args.args[2] == date.today()


async def test_dispatch_out_of_scope_record_is_404(
    client, mock_conn, as_principal
):
    as_principal(company_exec())
    mock_conn.fetch.return_value = [
        {"id": 7, "stock_group": "Gloirio"},
        {"id": 8, "stock_group": "Trend"},
    ]
    response = await client.post(
        "/api/order-book/records/dispatch", json={"ids": [7, 8]}
    )
    assert response.status_code == 404
    mock_conn.execute.assert_not_called()


async def test_dispatch_needs_ids(client):
    response = await client.post(
        "/api/order-book/records/dispatch", json={"ids": []}
    )
    assert response.status_code == 422


async def test_mark_slips_printed(client, mock_conn):
    mock_conn.fetch.return_value = [{"id": 7, "stock_group": "Gloirio"}]
    response = await client.post(
        "/api/order-book/records/slips-printed", json={"ids": [7]}
    )
    assert response.status_code == 204
    sql, ids = mock_conn.execute.call_args.args
    assert "slip_printed_at = now()" in sql and ids == [7]


async def test_missing_record_slip_is_404(client, mock_conn):
    mock_conn.fetch.return_value = []
    response = await client.post(
        "/api/order-book/records/slips-printed", json={"ids": [99]}
    )
    assert response.status_code == 404


async def test_saving_a_record_files_it_under_its_dealer(client, mock_conn):
    mock_conn.fetchrow.side_effect = [
        {"stock_group": "Gloirio"},
        {"name": "Zurich Season 8", "stock": 47},
        None,  # no dealer yet
    ]
    # dealer INSERT -> 42, then the record INSERT -> 7
    mock_conn.fetchval.side_effect = [42, 7]
    mock_conn.fetch.return_value = [RECORD_ROW]
    response = await client.post("/api/order-book/records", json=RECORD_BODY)
    assert response.status_code == 201
    lookup = mock_conn.fetchrow.call_args_list[-1]
    assert "FROM public.dealers" in lookup.args[0]
    assert lookup.args[1:] == ("Jaina Foam", "Aaron")
    dealer_call, insert_call = mock_conn.fetchval.call_args_list
    assert "INSERT INTO public.dealers" in dealer_call.args[0]
    assert "ON CONFLICT ((upper(name)), (upper(COALESCE(location, ''))))" in (
        " ".join(dealer_call.args[0].split())
    )
    assert dealer_call.args[3] is None  # never links a ledger by itself
    assert "dealer_id" in insert_call.args[0]
    assert insert_call.args[13] == 42


async def test_known_dealer_is_reused_without_insert(client, mock_conn):
    mock_conn.fetchrow.side_effect = [
        {"stock_group": "Gloirio"},
        {"name": "Zurich Season 8", "stock": 47},
        {"id": 42, "tally_party": "JAINA FOAM AARON"},
    ]
    mock_conn.fetchval.return_value = 7
    mock_conn.fetch.return_value = [RECORD_ROW]
    await client.post("/api/order-book/records", json=RECORD_BODY)
    (insert,) = mock_conn.fetchval.call_args_list
    assert "INSERT INTO public.catalog_records" in insert.args[0]
    assert insert.args[13] == 42
