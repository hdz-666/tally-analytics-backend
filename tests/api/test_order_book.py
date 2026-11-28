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
    "id": 7, "sent_on": date(2026, 10, 5), "catalog_id": 1,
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


async def test_negative_stock_saves_with_warning(client, mock_conn):
    mock_conn.fetchrow.side_effect = [
        {"stock_group": "Gloirio"},
        {"name": "Zurich Season 8", "stock": -2},
    ]
    mock_conn.fetchval.return_value = 7
    mock_conn.fetch.return_value = [RECORD_ROW]
    response = await client.post("/api/order-book/records", json=RECORD_BODY)
    assert response.status_code == 201
    [warning] = response.json()["warnings"]
    assert warning.startswith("Zurich Season 8 folder stock is now -2")


async def test_untracked_stock_saves_without_warning(client, mock_conn):
    # UPDATE ... WHERE stock IS NOT NULL matches nothing → None
    mock_conn.fetchrow.side_effect = [{"stock_group": "Gloirio"}, None]
    mock_conn.fetchval.return_value = 7
    mock_conn.fetch.return_value = [RECORD_ROW]
    response = await client.post("/api/order-book/records", json=RECORD_BODY)
    assert response.json()["warnings"] == []


async def test_returned_copies_are_not_taken_from_stock(client, mock_conn):
    mock_conn.fetchrow.side_effect = [
        {"stock_group": "Gloirio"}, {"name": "Z", "stock": 10},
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
         "returned_qty": 1},                         # old record
        {"name": "Old", "stock": 9},                 # return 4 boxes
        {"name": "Zurich Season 8", "stock": 47},    # take 3 folders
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
        {"catalog_id": 1, "type": "folder", "qty": 3, "returned_qty": 0},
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
