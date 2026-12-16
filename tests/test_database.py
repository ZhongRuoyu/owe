# Copyright (c) 2024 - 2026 Ruoyu Zhong
# SPDX-License-Identifier: MIT

import datetime as dt
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from owe import (
  BalanceConflictError,
  Database,
  DatabaseConnectionError,
  DatabaseIntegrityError,
  Record,
  RecordNotFoundError,
  RecordType,
  SqliteDatabase,
  User,
  UserAlreadyExistsError,
  UserNotFoundError,
)
from owe.durable_object_database import DurableObjectDatabase


class BindingCursor:
  """Emulate the Python Workers SDK conversion of SQL result rows."""

  def __init__(self, cursor: sqlite3.Cursor) -> None:
    self._rows = [dict(row) for row in cursor]

  def toArray(self) -> list[dict[str, Any]]:  # noqa: N802 - Workers API
    """Return rows as they would arrive through the JavaScript binding."""
    return [
      {
        key: int(float(value)) if isinstance(value, int) else value
        for key, value in row.items()
      }
      for row in self._rows
    ]


class BindingStorage:
  """Model synchronous Durable Object transactions using a local database."""

  def __init__(self, connection: sqlite3.Connection) -> None:
    self._connection = connection
    self._connection.row_factory = sqlite3.Row
    self._connection.execute("PRAGMA foreign_keys = ON")

  @property
  def sql(self) -> "BindingStorage":
    """Expose the SQL interface on the storage binding."""
    return self

  def exec(self, query: str, *bindings: str | int | None) -> BindingCursor:
    """Execute one SQL statement, reporting database errors like workerd."""
    try:
      return BindingCursor(self._connection.execute(query, bindings))
    except sqlite3.Error as error:
      msg = f"{error}: {error.sqlite_errorname}"
      raise RuntimeError(msg) from error

  def transactionSync(  # noqa: N802 - Workers API
    self,
    callback: Callable[[], None],
  ) -> None:
    """Roll back on exception, simulating type loss across the JS boundary."""
    self._connection.execute("BEGIN")
    try:
      callback()
    except Exception as error:
      self._connection.rollback()
      msg = "Python callback failed"
      raise RuntimeError(msg) from error
    self._connection.commit()


@pytest.fixture
def durable_database(database_path: Path) -> Iterator[DurableObjectDatabase]:
  """Create an initialized SQLite-backed test storage binding."""
  with closing(sqlite3.connect(database_path, isolation_level=None)) as conn:
    db = DurableObjectDatabase(BindingStorage(conn))
    db.init()
    yield db


@pytest.fixture(params=["sqlite", "durable-object"])
def database(
  database_path: Path,
  request: pytest.FixtureRequest,
) -> Iterator[Database]:
  """Run the ledger contract against both SQLite interfaces."""
  if request.param == "sqlite":
    db = SqliteDatabase(database_path, create=True)
    db.init()
    yield db
  else:
    yield request.getfixturevalue("durable_database")


def add_users(database: Database) -> None:
  """Insert a deterministic set of users."""
  database.add_user(User(id="alice", name="Alice"))
  database.add_user(User(id="bob", name="Bob"))
  database.add_user(User(id="carol", name="Carol"))


def make_record(
  *,
  lender: str = "alice",
  borrower: str = "bob",
  amount: int = 100,
  active: bool = True,
  remarks: str | None = "Dinner",
) -> Record:
  """Create a deterministic record for database tests."""
  created_at = dt.datetime(2026, 6, 8, 12, 30, tzinfo=dt.UTC)
  return Record(
    type=RecordType.DEBT,
    lender=lender,
    borrower=borrower,
    amount=amount,
    created_by="alice",
    created_at=created_at,
    remarks=remarks,
    active=active,
  )


def test_init_creates_empty_database(database: Database) -> None:
  """Ensure schema initialization creates readable empty tables."""
  assert database.get_users() == []
  assert database.get_records() == []
  assert database.get_net_balances() == {}


def test_open_missing_database_without_create_fails(
  database_path: Path,
) -> None:
  """Ensure read-write mode does not create missing database files."""
  database = SqliteDatabase(database_path, create=False)

  with pytest.raises(DatabaseConnectionError):
    database.get_users()


def test_sync_users_replaces_roster(database: Database) -> None:
  """Allow name swaps, new users, status changes, and reuse of freed names."""
  add_users(database)
  database.set_user_active("alice", active=False)
  users = [
    User("bob", "Alice", active=False),
    User("alice", "Bob"),
    User("dave", "Carol"),
  ]
  database.sync_users(users)
  database.sync_users(users)
  assert database.get_users() == users
  database.sync_users([])
  assert database.get_users() == []


def test_sync_users_preserves_history(database: Database) -> None:
  """Retain lenders, borrowers, and creators even on canceled records."""
  add_users(database)
  database.add_user(User("dave", "Dave"))
  records = [make_record(), make_record(borrower="carol", active=False)]
  records[1].created_by = "dave"
  database.add_records(records)
  balances = database.get_net_balances()

  database.sync_users([])
  database.sync_users([])
  assert database.get_users() == [
    User("alice", "Alice", active=False),
    User("bob", "Bob", active=False),
    User("carol", "Carol", active=False),
    User("dave", "Dave", active=False),
  ]
  assert database.get_records() == records
  assert database.get_net_balances() == balances

  database.sync_users([User("bob", "Robert")])
  assert database.get_users(active_only=True) == [User("bob", "Robert")]


def test_sync_users_rolls_back_name_conflict(database: Database) -> None:
  """A retained user's name cannot be assigned to another ID."""
  add_users(database)
  database.add_records([make_record()])
  original = database.get_users()
  with pytest.raises(DatabaseIntegrityError):
    database.sync_users([User("bob", "Robert"), User("dave", "Alice")])
  assert database.get_users() == original


def test_add_and_get_users_orders_by_name(database: Database) -> None:
  """Ensure users are persisted and ordered by display name."""
  database.add_user(User(id="charlie", name="Charlie"))
  database.add_user(User(id="alice", name="Alice"))
  database.add_user(User(id="bob", name="Bob", active=False))

  users = database.get_users()

  assert [user.id for user in users] == ["alice", "bob", "charlie"]
  assert [user.name for user in users] == ["Alice", "Bob", "Charlie"]
  assert [user.id for user in database.get_users(active_only=True)] == [
    "alice",
    "charlie",
  ]


def test_add_user_rejects_duplicate_id_or_name(database: Database) -> None:
  """Ensure user uniqueness constraints are surfaced as domain errors."""
  database.add_user(User(id="alice", name="Alice"))

  with pytest.raises(UserAlreadyExistsError):
    database.add_user(User(id="alice", name="Other Alice"))
  with pytest.raises(UserAlreadyExistsError):
    database.add_user(User(id="other-alice", name="Alice"))


def test_set_user_active_updates_and_rejects_missing_user(
  database: Database,
) -> None:
  """Ensure user activation updates rows and reports missing users."""
  database.add_user(User(id="alice", name="Alice"))
  expected_count = 1

  assert database.set_user_active("alice", active=False) == expected_count
  assert database.get_users()[0] == User(id="alice", name="Alice", active=False)
  assert database.set_user_active("alice", active=True) == expected_count
  assert database.get_users(active_only=True) == [
    User(id="alice", name="Alice"),
  ]
  with pytest.raises(UserNotFoundError):
    database.set_user_active("missing", active=True)


def test_add_records_assigns_ids_and_round_trips_fields(
  database: Database,
) -> None:
  """Ensure records are inserted with generated IDs and preserved fields."""
  add_users(database)
  expected_first_record_id = 1
  expected_second_record_id = 2
  dinner_amount = 100
  taxi_amount = 30
  created_at = dt.datetime(2026, 6, 8, 12, 30, tzinfo=dt.UTC)
  records = [
    make_record(amount=dinner_amount),
    make_record(
      lender="bob",
      borrower="carol",
      amount=taxi_amount,
      remarks=None,
    ),
  ]

  database.add_records(records)

  assert [record.id for record in records] == [
    expected_first_record_id,
    expected_second_record_id,
  ]
  persisted = database.get_records()
  assert len(persisted) == expected_second_record_id
  assert persisted[0] == Record(
    id=expected_first_record_id,
    type=RecordType.DEBT,
    lender="alice",
    borrower="bob",
    amount=dinner_amount,
    created_by="alice",
    created_at=created_at,
    remarks="Dinner",
    active=True,
  )
  assert persisted[1].remarks is None


def test_add_records_checks_current_balances(database: Database) -> None:
  """Match zero balances and reject a plan invalidated by a cancellation."""
  add_users(database)
  debt = make_record()
  database.add_records([debt], expected_balances={"carol": 0})
  assert debt.id is not None
  expected = database.get_net_balances()
  database.set_records_active([debt.id], active=False)

  payment = make_record(lender="bob", borrower="alice")
  payment.type = RecordType.PAYMENT
  with pytest.raises(BalanceConflictError):
    database.add_records([payment], expected_balances=expected)
  assert payment.id is None

  database.set_records_active([debt.id], active=True)
  database.add_records([payment], expected_balances=expected)
  assert database.get_records() == [debt, payment]
  database.add_records([make_record()], expected_balances={})


def test_add_records_rolls_back_on_constraint_violation(
  database: Database,
) -> None:
  """Ensure invalid record batches do not partially insert."""
  add_users(database)
  records = [
    make_record(lender="alice", borrower="bob"),
    make_record(lender="alice", borrower="missing"),
    make_record(lender="alice", borrower="alice"),
  ]

  with pytest.raises(DatabaseIntegrityError):
    database.add_records(records)

  assert database.get_records() == []
  assert all(record.id is None for record in records)


def test_get_records_filters_active_records(database: Database) -> None:
  """Ensure inactive records are returned only when requested."""
  add_users(database)
  expected_first_record_id = 1
  expected_second_record_id = 2
  records = [
    make_record(active=True),
    make_record(lender="bob", borrower="carol", active=False),
  ]
  database.add_records(records)

  assert [record.id for record in database.get_records()] == [
    expected_first_record_id,
    expected_second_record_id,
  ]
  assert [record.id for record in database.get_records(active_only=True)] == [
    expected_first_record_id,
  ]


def test_set_records_active_updates_batch(database: Database) -> None:
  """Return the changed IDs when canceling and restoring records."""
  add_users(database)
  records = [
    make_record(active=True),
    make_record(lender="bob", borrower="carol", active=True),
  ]
  database.add_records(records)

  assert database.set_records_active([1, 2], active=False) == [1, 2]
  assert [record.active for record in database.get_records()] == [False, False]
  assert database.set_records_active([1], active=True) == [1]
  assert [record.id for record in database.get_records(active_only=True)] == [1]


def test_set_records_active_reports_each_change_once(
  database: Database,
) -> None:
  """Omit unchanged and duplicate IDs so an undo affects only this write."""
  add_users(database)
  database.add_records(
    [make_record(), make_record(active=False), make_record()]
  )
  ids = [3, 2, 1, 3]

  changed = database.set_records_active(ids, active=False)
  assert changed == [3, 1]
  assert database.set_records_active(ids, active=False) == []
  assert database.set_records_active(changed, active=True) == changed
  assert [row.active for row in database.get_records()] == [True, False, True]


def test_set_records_active_rejects_missing_ids_and_rolls_back(
  database: Database,
) -> None:
  """Ensure missing record IDs reject the whole status update."""
  add_users(database)
  first_record_id = 1
  missing_record_id = 3
  database.add_records([make_record()])

  with pytest.raises(RecordNotFoundError):
    database.set_records_active(
      [first_record_id, missing_record_id],
      active=False,
    )

  assert database.get_records()[0].active is True


def test_get_net_balances_uses_active_records_only(database: Database) -> None:
  """Ensure balances include only active records."""
  add_users(database)
  dinner_amount = 100
  taxi_amount = 30
  ignored_amount = 999
  expected_alice_balance = 100
  expected_bob_balance = -70
  expected_carol_balance = -30
  database.add_records(
    [
      make_record(amount=dinner_amount),
      make_record(lender="bob", borrower="carol", amount=taxi_amount),
      make_record(
        lender="carol",
        borrower="alice",
        amount=ignored_amount,
        active=False,
      ),
    ]
  )

  assert database.get_net_balances() == {
    "alice": expected_alice_balance,
    "bob": expected_bob_balance,
    "carol": expected_carol_balance,
  }


def test_database_persists_rows_across_instances(
  database: Database,
  database_path: Path,
) -> None:
  """Ensure data can be read through a new database instance."""
  add_users(database)
  expected_record_count = 1
  database.add_records([make_record()])

  reopened_database = SqliteDatabase(database_path, create=False)

  assert reopened_database.get_users(active_only=True) == [
    User(id="alice", name="Alice"),
    User(id="bob", name="Bob"),
    User(id="carol", name="Carol"),
  ]
  assert len(reopened_database.get_records()) == expected_record_count


def test_exact_integer_amounts(database: Database) -> None:
  """Keep cents exactly representable across the JavaScript boundary."""
  add_users(database)
  amount = (1 << 53) + 1
  database.add_records([make_record(amount=amount)])
  assert database.get_records()[0].amount == amount
  assert database.get_net_balances() == {"alice": amount, "bob": -amount}
