# Copyright (c) 2024 - 2026 Ruoyu Zhong
# SPDX-License-Identifier: MIT

import datetime as dt
import json
import logging
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from typing import Any
from unittest.mock import patch

import pytest
from starlette import status
from starlette.testclient import TestClient

from owe import (
  DatabaseError,
  Record,
  RecordType,
  SqliteDatabase,
  User,
)
from owe.app.api import API
from owe.app.config import load_config
from owe.app.telegram_announcer import TelegramAnnouncer

MISSING_RECORD_ID = 999


class SpyTelegramAnnouncer(TelegramAnnouncer):
  """Telegram announcer test double that records scheduled calls."""

  record_announcements: list[tuple[list[Record], list[User]]]
  status_announcements: list[tuple[list[Record], list[User], str, bool]]

  def __init__(self) -> None:
    self.record_announcements = []
    self.status_announcements = []

  async def announce_records(
    self,
    records: list[Record],
    users: list[User],
  ) -> None:
    """Record new-record announcements instead of posting to Telegram."""
    self.record_announcements.append((records, users))

  async def announce_record_status_change(
    self,
    records: list[Record],
    users: list[User],
    requester: str,
    *,
    active: bool,
  ) -> None:
    """Record status-change announcements instead of posting to Telegram."""
    self.status_announcements.append((records, users, requester, active))


@pytest.fixture
def database(database_path: Path) -> SqliteDatabase:
  """Seed a ledger with active and inactive users."""
  database = SqliteDatabase(database_path, create=True)
  database.init()
  database.add_user(User(id="alice", name="Alice"))
  database.add_user(User(id="bob", name="Bob"))
  database.add_user(User(id="carol", name="Carol"))
  database.add_user(User(id="dave", name="Dave", active=False))
  return database


@pytest.fixture
def api(database_path: Path, database: SqliteDatabase) -> API:
  """Build an isolated API without reading the host environment."""
  config = load_config(get={"OWE_DATABASE": str(database_path)}.get)
  return API(config, database, announcer=None)


@pytest.fixture
def client(api: API) -> Iterator[TestClient]:
  """Serve all requests for one test on the same event loop."""
  with TestClient(api) as client:
    yield client


def record_body(
  *,
  lender: str = "alice",
  borrowers: list[str] | None = None,
  amount: int = 100,
) -> dict[str, Any]:
  """Return a valid add-record request body with overridable fields."""
  return {
    "type": RecordType.DEBT.value,
    "lender": lender,
    "borrowers": borrowers or ["bob"],
    "amount": amount,
    "remarks": "Dinner",
  }


def make_record(
  *,
  lender: str = "alice",
  borrower: str = "bob",
  amount: int = 100,
  active: bool = True,
) -> Record:
  """Create a deterministic record for API tests."""
  return Record(
    type=RecordType.DEBT,
    lender=lender,
    borrower=borrower,
    amount=amount,
    created_by="alice",
    created_at=dt.datetime(2026, 6, 8, 12, 30, tzinfo=dt.UTC),
    remarks=None,
    active=active,
  )


def test_get_config_returns_client_config(api: API, client: TestClient) -> None:
  """Ensure the config endpoint returns client-facing settings."""
  api.config.currency = "SGD"

  response = client.get("/config")

  assert response.status_code == status.HTTP_200_OK
  assert response.json() == {"currency": "SGD"}


def test_get_users_returns_active_users_only(client: TestClient) -> None:
  """Ensure inactive users are hidden from API user lookup."""
  response = client.get("/users")

  body = response.json()
  assert response.status_code == status.HTTP_200_OK
  assert body["success"] is True
  assert body["users"] == [
    {"id": "alice", "name": "Alice", "active": True},
    {"id": "bob", "name": "Bob", "active": True},
    {"id": "carol", "name": "Carol", "active": True},
  ]


@pytest.mark.parametrize(
  ("path", "allowed"),
  [
    ("/config", {"GET", "HEAD"}),
    ("/users", {"GET", "HEAD"}),
    ("/records", {"GET", "HEAD", "POST"}),
    ("/records/status", {"PATCH"}),
    ("/summary", {"GET", "HEAD"}),
  ],
)
def test_allowed_methods(
  client: TestClient, path: str, allowed: set[str]
) -> None:
  """Advertise the allowed methods and support HEAD on every GET route."""
  response = client.delete(path)
  assert response.status_code == status.HTTP_405_METHOD_NOT_ALLOWED
  assert set(response.headers["Allow"].split(", ")) == allowed
  assert response.json() == {"success": False, "error": "Method Not Allowed"}

  response = client.head(path)
  expected = (
    status.HTTP_200_OK
    if "HEAD" in allowed
    else status.HTTP_405_METHOD_NOT_ALLOWED
  )
  assert response.status_code == expected
  assert response.content == b""


def test_slow_ledger_does_not_block_config(
  api: API, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
  """Serve an unrelated request while a ledger query waits."""
  started = Event()
  release = Event()

  def get_records() -> list[Record]:
    started.set()
    assert release.wait(timeout=5)
    return []

  monkeypatch.setattr(api.ledger, "get_records", get_records)
  with ThreadPoolExecutor(max_workers=1) as pool:
    pending = pool.submit(client.get, "/records")
    try:
      assert started.wait(timeout=5)
      assert client.get("/config").status_code == status.HTTP_200_OK
    finally:
      release.set()
    assert pending.result().status_code == status.HTTP_200_OK


def test_get_records_returns_active_and_inactive_records(
  client: TestClient,
  database: SqliteDatabase,
) -> None:
  """Ensure record lookup returns the complete audit trail."""
  records = [
    make_record(active=True),
    make_record(lender="bob", borrower="carol", amount=40, active=False),
  ]
  database.add_records(records)

  response = client.get("/records")

  body = response.json()
  response_records = body["records"]
  assert response.status_code == status.HTTP_200_OK
  assert body["success"] is True
  assert [record["id"] for record in response_records] == [1, 2]
  assert [record["active"] for record in response_records] == [True, False]
  assert [record["amount"] for record in response_records] == [100, 40]
  assert response.headers["content-type"] == "application/json"
  assert response_records[0]["created_at"] == "2026-06-08T12:30:00Z"


def test_add_and_get_records_share_millisecond_timestamp(
  client: TestClient,
) -> None:
  """Truncate creation time to the milliseconds preserved by the database."""
  with patch("owe.record.dt") as clock:
    clock.datetime.now.return_value = dt.datetime.fromisoformat(
      "2026-06-08T12:30:00.123987Z"
    )
    created = client.post("/records", json=record_body()).json()["records"][0]

  fetched = client.get("/records").json()["records"][0]
  assert created["created_at"] == "2026-06-08T12:30:00.123000Z"
  assert fetched["created_at"] == created["created_at"]


def test_add_records_accepts_json_without_remarks(
  client: TestClient, database: SqliteDatabase
) -> None:
  """Accept a JSON media type with parameters and an omitted optional field."""
  body = record_body()
  del body["remarks"]
  response = client.post(
    "/records",
    json=body,
    headers={"Content-Type": "application/json; charset=utf-8"},
  )
  assert response.status_code == status.HTTP_200_OK
  assert response.json()["records"][0]["remarks"] is None
  assert database.get_records()[0].remarks is None


@pytest.mark.parametrize("body", [b"", b"{", b"\xff"])
def test_add_records_rejects_malformed_json(
  client: TestClient, database: SqliteDatabase, body: bytes
) -> None:
  """Return a short JSON error for an unreadable request."""
  response = client.post(
    "/records", content=body, headers={"Content-Type": "application/json"}
  )
  assert response.status_code == status.HTTP_400_BAD_REQUEST
  assert response.json() == {"success": False, "error": "Invalid JSON"}
  assert database.get_records() == []


@pytest.mark.parametrize("headers", [{}, {"Content-Type": "text/plain"}])
def test_add_records_requires_json_content_type(
  client: TestClient, database: SqliteDatabase, headers: dict[str, str]
) -> None:
  """Reject even valid record data without a JSON content type."""
  response = client.post(
    "/records", content=json.dumps(record_body()).encode(), headers=headers
  )
  assert response.status_code == status.HTTP_415_UNSUPPORTED_MEDIA_TYPE
  assert "application/json" in response.json()["error"]
  assert database.get_records() == []


def test_add_records_creates_split_records_with_request_header_identity(
  api: API,
  client: TestClient,
) -> None:
  """Ensure record creation validates users, splits, and stores creator."""
  api.config.request_id_header = "X-Owe-User"

  response = client.post(
    "/records",
    json=record_body(
      borrowers=["alice", "bob", "carol"],
      amount=101,
    ),
    headers={"X-Owe-User": "creator@example.com"},
  )

  body = response.json()
  response_records = body["records"]
  assert response.status_code == status.HTTP_200_OK
  assert body["success"] is True
  assert [record["borrower"] for record in response_records] == [
    "bob",
    "carol",
  ]
  assert [record["amount"] for record in response_records] == [34, 34]
  assert {record["created_by"] for record in response_records} == {
    "creator@example.com"
  }


def test_add_records_uses_trusted_proxy_ip_when_configured(
  api: API,
  client: TestClient,
) -> None:
  """Ensure requester identity can come from the first forwarded IP."""
  api.config.trust_proxy = True

  response = client.post(
    "/records",
    json=record_body(),
    headers={"X-Forwarded-For": "198.51.100.7, 10.0.0.1"},
  )

  body = response.json()
  response_records = body["records"]
  assert response.status_code == status.HTTP_200_OK
  assert response_records[0]["created_by"] == "198.51.100.7"


def test_add_records_falls_back_to_remote_address(api: API) -> None:
  """Ensure requester identity falls back to the ASGI client host."""
  with TestClient(api, client=("203.0.113.9", 456)) as remote:
    response = remote.post("/records", json=record_body())

  body = response.json()
  response_records = body["records"]
  assert response.status_code == status.HTTP_200_OK
  assert response_records[0]["created_by"] == "203.0.113.9"


def test_add_records_rejects_unknown_lender(client: TestClient) -> None:
  """Ensure records cannot be created for an unknown lender."""
  response = client.post(
    "/records",
    json=record_body(lender="missing"),
  )

  assert response.status_code == status.HTTP_400_BAD_REQUEST
  assert response.json() == {
    "success": False,
    "error": "Unknown lender: missing",
  }


def test_add_records_rejects_inactive_borrower(client: TestClient) -> None:
  """Ensure inactive users are rejected as add-record participants."""
  response = client.post(
    "/records",
    json=record_body(borrowers=["dave"]),
  )

  assert response.status_code == status.HTTP_400_BAD_REQUEST
  assert response.json() == {
    "success": False,
    "error": "Unknown borrower(s): dave",
  }


def test_add_records_rejects_duplicate_borrowers(client: TestClient) -> None:
  """Ensure duplicate borrower IDs return a client error."""
  response = client.post(
    "/records",
    json=record_body(borrowers=["bob", "bob"]),
  )

  assert response.status_code == status.HTTP_400_BAD_REQUEST
  assert response.json() == {
    "success": False,
    "error": "Borrowers must be unique",
  }


def test_add_records_rejects_lender_only_borrowers(client: TestClient) -> None:
  """Ensure borrower lists that produce no records return a client error."""
  response = client.post(
    "/records",
    json=record_body(borrowers=["alice"]),
  )

  assert response.status_code == status.HTTP_400_BAD_REQUEST
  assert response.json() == {
    "success": False,
    "error": "At least one borrower must differ from the lender",
  }


def test_add_records_rejects_invalid_schema(
  client: TestClient, database: SqliteDatabase
) -> None:
  """Report the invalid field without returning the submitted data."""
  response = client.post(
    "/records",
    json={
      "type": RecordType.DEBT.value,
      "lender": "alice",
      "borrowers": ["bob"],
      "amount": "100",
      "remarks": None,
    },
  )

  assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
  body = response.json()
  assert body["success"] is False
  assert body["error"].startswith("Invalid amount:")
  assert "100" not in body["error"]
  assert database.get_records() == []


def test_concurrent_settlements_use_the_same_plan_once(
  api: API, client: TestClient, database: SqliteDatabase
) -> None:
  """Only one caller can settle and announce the same balance snapshot."""
  database.add_records([make_record()])
  announcer = SpyTelegramAnnouncer()
  api.announcer = announcer
  body = {
    "type": "PAYMENT",
    "lender": "bob",
    "borrowers": ["alice"],
    "amount": 100,
    "expected_balances": {"alice": 100, "bob": -100, "carol": 0},
  }
  with ThreadPoolExecutor(max_workers=2) as pool:
    writes = [pool.submit(client.post, "/records", json=body) for _ in range(2)]
    codes = sorted(write.result().status_code for write in writes)
  assert codes == [status.HTTP_200_OK, status.HTTP_409_CONFLICT]
  assert client.get("/summary").json()["summary"] == []
  assert len(announcer.record_announcements) == 1


def test_add_records_announces_created_records(
  api: API, client: TestClient
) -> None:
  """Ensure configured Telegram announcements receive created records."""
  announcer = SpyTelegramAnnouncer()
  api.announcer = announcer

  response = client.post(
    "/records",
    json=record_body(borrowers=["bob", "carol"]),
  )

  assert response.status_code == status.HTTP_200_OK
  assert len(announcer.record_announcements) == 1
  records, users = announcer.record_announcements[0]
  assert [record.borrower for record in records] == ["bob", "carol"]
  assert [user.id for user in users] == ["alice", "bob", "carol"]


def test_set_records_active_updates_existing_records(
  client: TestClient,
  database: SqliteDatabase,
) -> None:
  """Ensure status updates apply to existing record IDs."""
  database.add_records([make_record(), make_record(amount=40)])

  response = client.patch(
    "/records/status",
    json={
      "ids": [1, 2],
      "active": False,
    },
  )

  assert response.status_code == status.HTTP_200_OK
  assert response.json() == {"success": True, "changed_ids": [1, 2]}
  assert [record.active for record in database.get_records()] == [
    False,
    False,
  ]


def test_undo_preserves_another_clients_cancellation(
  client: TestClient,
  database: SqliteDatabase,
  caplog: pytest.LogCaptureFixture,
) -> None:
  """Undo a stale batch without restoring an independently canceled record."""
  caplog.set_level(logging.INFO, logger="owe.app.api")
  database.add_records([make_record(), make_record(amount=40)])
  database.set_records_active([1], active=False)

  response = client.patch(
    "/records/status", json={"ids": [1, 2], "active": False}
  )
  changed = response.json()["changed_ids"]
  assert changed == [2]
  undo = client.patch("/records/status", json={"ids": changed, "active": True})
  assert undo.json() == {"success": True, "changed_ids": [2]}
  assert [row.active for row in database.get_records()] == [False, True]
  assert "1 record(s) canceled: [2]" in caplog.messages
  assert "1 record(s) activated: [2]" in caplog.messages


def test_set_records_active_rejects_missing_ids_and_rolls_back(
  client: TestClient,
  database: SqliteDatabase,
) -> None:
  """Ensure missing record IDs return 404 and do not partially update."""
  database.add_records([make_record()])

  response = client.patch(
    "/records/status",
    json={
      "ids": [1, MISSING_RECORD_ID],
      "active": False,
    },
  )

  assert response.status_code == status.HTTP_404_NOT_FOUND
  assert response.json() == {
    "success": False,
    "error": "One or more records were not found",
  }
  assert database.get_records()[0].active is True


def test_set_records_active_rejects_invalid_schema(client: TestClient) -> None:
  """Reject malformed status-update payloads."""
  response = client.patch(
    "/records/status",
    json={
      "ids": [],
      "active": False,
    },
  )

  assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
  assert response.json()["error"].startswith("Invalid ids:")


def test_set_records_active_announces_status_change(
  api: API,
  client: TestClient,
  database: SqliteDatabase,
) -> None:
  """Announce only records that changed and skip repeated requests."""
  announcer = SpyTelegramAnnouncer()
  api.config.request_id_header = "X-Owe-User"
  api.announcer = announcer
  database.add_records([make_record(), make_record(active=False)])

  response = client.patch(
    "/records/status",
    json={
      "ids": [1, 2],
      "active": False,
    },
    headers={"X-Owe-User": "auditor@example.com"},
  )

  assert response.status_code == status.HTTP_200_OK
  assert len(announcer.status_announcements) == 1
  records, users, requester, active = announcer.status_announcements[0]
  assert [record.id for record in records] == [1]
  assert [user.id for user in users] == ["alice", "bob", "carol", "dave"]
  assert requester == "auditor@example.com"
  assert active is False

  repeated = client.patch(
    "/records/status", json={"ids": [1, 2], "active": False}
  )
  assert repeated.json() == {"success": True, "changed_ids": []}
  assert len(announcer.status_announcements) == 1


def test_get_summary_returns_alias_keys(
  client: TestClient, database: SqliteDatabase
) -> None:
  """Ensure summaries serialize settlement direction with API field aliases."""
  database.add_records(
    [
      make_record(amount=100),
      make_record(lender="bob", borrower="carol", amount=40),
    ]
  )

  response = client.get("/summary")

  assert response.status_code == status.HTTP_200_OK
  assert response.json() == {
    "success": True,
    "summary": [
      {"from": "bob", "to": "alice", "amount": 60},
      {"from": "carol", "to": "alice", "amount": 40},
    ],
  }


@pytest.mark.parametrize(
  ("path", "method_name"),
  [
    ("/users", "get_users"),
    ("/records", "get_records"),
    ("/summary", "get_summary"),
  ],
)
def test_database_errors_return_generic_500(
  monkeypatch: pytest.MonkeyPatch,
  api: API,
  client: TestClient,
  path: str,
  method_name: str,
) -> None:
  """Ensure database failures are hidden behind a generic API error."""

  def raise_database_error(**_kwargs: object) -> object:
    msg = "boom"
    raise DatabaseError(msg)

  monkeypatch.setattr(api.ledger, method_name, raise_database_error)

  response = client.get(path)

  assert response.status_code == status.HTTP_500_INTERNAL_SERVER_ERROR
  assert response.json() == {
    "success": False,
    "error": "Database error",
  }
