# Copyright (c) 2026 Ruoyu Zhong
# SPDX-License-Identifier: MIT

from collections.abc import Callable
from typing import Any, Protocol

from . import _sql as sql
from .currency import Currency
from .database import (
  Database,
  DatabaseConfigurationError,
  DatabaseError,
  DatabaseInitializationError,
  DatabaseIntegrityError,
  RecordNotFoundError,
  UserAlreadyExistsError,
  UserNotFoundError,
)
from .record import Record
from .user import User


class _Cursor(Protocol):
  def toArray(self) -> list[dict[str, Any]]: ...  # noqa: N802 - Workers API


class _Sql(Protocol):
  def exec(self, query: str, *bindings: str | int | None) -> _Cursor: ...


class _Storage(Protocol):
  @property
  def sql(self) -> _Sql: ...

  def transactionSync(  # noqa: N802 - Workers API
    self,
    callback: Callable[[], None],
  ) -> None: ...


class DurableObjectDatabase(Database):
  """Store one Owe ledger in a SQLite-backed Durable Object."""

  def __init__(self, storage: _Storage) -> None:
    """Use the storage binding belonging to the current Durable Object."""
    self._storage = storage

  def _query(
    self,
    query: str,
    *bindings: str | int | None,
  ) -> list[dict[str, Any]]:
    # Bind integers as text. SQLite applies the column's integer affinity,
    # keeping all 64 bits even when a value exceeds JavaScript's precision.
    if any(
      isinstance(value, int) and not -(1 << 63) <= value < (1 << 63)
      for value in bindings
    ):
      msg = "Integer exceeds the SQLite signed 64-bit range"
      raise DatabaseIntegrityError(msg)
    values = [
      str(int(value)) if isinstance(value, int) else value for value in bindings
    ]
    try:
      return self._storage.sql.exec(query, *values).toArray()
    except Exception as error:
      # Workers reports SQLite errors as JavaScript exceptions.
      message = str(error)
      if (
        "constraint failed" in message.lower() or "SQLITE_CONSTRAINT" in message
      ):
        raise DatabaseIntegrityError(message) from error
      raise DatabaseError(message) from error

  def _transaction(self, callback: Callable[[], None]) -> None:
    # Retain domain exceptions while JS rolls back. The exception that comes
    # back across the language boundary can be a generic JavaScript error.
    failure = None

    def run() -> None:
      nonlocal failure
      try:
        callback()
      except DatabaseError as error:
        failure = error
        raise

    try:
      self._storage.transactionSync(run)
    except Exception as error:
      if failure is error:
        raise
      if failure is not None:
        raise failure from error
      raise DatabaseError(str(error)) from error

  def init(self, *, currency: Currency | None = None) -> None:
    """Create the schema and check the currency in one transaction."""

    def create_schema() -> None:
      for statement, bindings in sql.initialize(currency):
        self._query(statement, *bindings)
      self._verify_currency(self.get_currency(), currency)

    try:
      self._transaction(create_schema)
    except DatabaseConfigurationError:
      raise
    except DatabaseError as error:
      raise DatabaseInitializationError(str(error)) from error

  def get_currency(self) -> Currency:
    """Read the stored currency and exponent from the Durable Object."""
    rows = self._query(sql.GET_CURRENCY)
    if not rows:
      msg = "Ledger currency has not been initialized"
      raise DatabaseConfigurationError(msg)
    row = rows[0]
    return self._stored_currency(row["currency"], row["currency_exponent"])

  def sync_users(self, users: list[User]) -> None:
    """Synchronize users in one Durable Object transaction."""

    def sync() -> None:
      for statement, values in sql.user_changes(self.get_users(), users):
        self._query(statement, *values)

    self._transaction(sync)

  def get_users(self, *, active_only: bool = False) -> list[User]:
    """Fetch users ordered by display name."""
    rows = self._query(sql.get_users(active_only=active_only))
    return [User.from_database_row(row) for row in rows]

  def add_user(self, user: User) -> None:
    """Insert a user, reporting a conflict on either the ID or display name."""
    rows = self._query(
      sql.ADD_USER + " ON CONFLICT DO NOTHING RETURNING id",
      *user.to_insert_values(),
    )
    if not rows:
      msg = "User with the same ID or name already exists"
      raise UserAlreadyExistsError(msg)

  def set_user_active(self, user_id: str, *, active: bool) -> int:
    """Update one user's active flag, or report a missing user."""
    rows = self._query(sql.SET_USER_ACTIVE + " RETURNING id", active, user_id)
    if not rows:
      msg = f"No user found with ID {user_id}"
      raise UserNotFoundError(msg)
    return len(rows)

  def get_records(self, *, active_only: bool = False) -> list[Record]:
    """Fetch records ordered by ID without losing integer precision."""
    # The SQL binding returns JavaScript Numbers. Request text for columns
    # whose SQLite integer values can exceed the range of exact JS integers.
    rows = self._query(
      sql.get_records(active_only=active_only, integer_text=True)
    )
    for row in rows:
      row["id"] = int(row["id"])
      row["amount"] = int(row["amount"])
    return [Record.from_database_row(row) for row in rows]

  def add_records(
    self,
    records: list[Record],
    *,
    expected_balances: dict[str, int] | None = None,
  ) -> None:
    """Check any expected balances and insert records with generated IDs."""
    ids = []

    def insert() -> None:
      if expected_balances is not None:
        self._check_balances(self.get_net_balances(), expected_balances)
      for record in records:
        rows = self._query(
          sql.ADD_RECORD + " RETURNING CAST(id AS TEXT) AS id",
          *record.to_insert_values(),
        )
        ids.append(int(rows[0]["id"]))

    self._transaction(insert)
    for record, record_id in zip(records, ids, strict=True):
      record.id = record_id

  def set_records_active(self, ids: list[int], *, active: bool) -> list[int]:
    """Return changed IDs, rolling back the batch if any record is missing."""
    changed = []

    def update() -> None:
      for record_id in ids:
        rows = self._query(
          sql.SET_RECORD_ACTIVE + " RETURNING 1 AS matched",
          active,
          record_id,
          active,
        )
        if rows:
          changed.append(record_id)
        elif not self._query(sql.RECORD_EXISTS, record_id):
          msg = "One or more records were not found"
          raise RecordNotFoundError(msg)

    self._transaction(update)
    return changed

  def get_net_balances(self) -> dict[str, int]:
    """Return exact per-user net balances from the shared SQLite view."""
    rows = self._query(
      "SELECT user, CAST(balance AS TEXT) AS balance FROM UserBalances"
    )
    return {row["user"]: int(row["balance"]) for row in rows}
