# Copyright (c) 2024 - 2026 Ruoyu Zhong
# SPDX-License-Identifier: MIT

from contextlib import closing
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.request import pathname2url

from . import _sql as sql
from .currency import Currency
from .database import (
  Database,
  DatabaseConfigurationError,
  DatabaseConnectionError,
  DatabaseError,
  DatabaseInitializationError,
  DatabaseIntegrityError,
  RecordNotFoundError,
  UserAlreadyExistsError,
  UserNotFoundError,
)
from .record import Record
from .user import User

if TYPE_CHECKING:
  import sqlite3

SQLITE_DEFAULT_CONNECT_TIMEOUT = 5
SQLITE_DEFAULT_BUSY_TIMEOUT_MS = 5000


class SqliteDatabase(Database):
  """An SQLite database backend for managing users and records."""

  _uri: str
  _connect_timeout: float
  _busy_timeout_ms: int

  def __init__(
    self,
    path: Path,
    *,
    create: bool,
    connect_timeout: float = SQLITE_DEFAULT_CONNECT_TIMEOUT,
    busy_timeout_ms: int = SQLITE_DEFAULT_BUSY_TIMEOUT_MS,
  ) -> None:
    """Initialize the SQLite database with a database file path."""
    file = pathname2url(str(path))
    mode = "rwc" if create else "rw"
    self._uri = f"file:{file}?mode={mode}"
    self._connect_timeout = connect_timeout
    self._busy_timeout_ms = busy_timeout_ms

  def init(self, *, currency: Currency | None = None) -> None:
    """Create the schema and check the currency in one transaction."""
    with closing(self._connect()) as conn, conn:
      try:
        conn.execute("BEGIN IMMEDIATE")
        for statement, bindings in sql.initialize(currency):
          conn.execute(statement, bindings)
        self._verify_currency(self._get_currency(conn), currency)
      except conn.Error as error:
        msg = f"Failed to initialize the database at {self._uri}: {error}"
        raise DatabaseInitializationError(msg) from error

  def get_currency(self) -> Currency:
    """Read the ledger currency without creating or modifying the database."""
    with closing(self._connect()) as conn:
      try:
        return self._get_currency(conn)
      except conn.Error as error:
        msg = f"Failed to fetch ledger currency: {error}"
        raise DatabaseError(msg) from error

  def _get_currency(self, conn: "sqlite3.Connection") -> Currency:
    row = conn.execute(sql.GET_CURRENCY).fetchone()
    if row is None:
      msg = "Ledger currency has not been initialized"
      raise DatabaseConfigurationError(msg)
    return self._stored_currency(row["currency"], row["currency_exponent"])

  def sync_users(self, users: list[User]) -> None:
    """Synchronize users while preventing concurrent writers during the read."""
    with closing(self._connect()) as conn, conn:
      try:
        conn.execute("BEGIN IMMEDIATE")
        current = self._get_users(conn, active_only=False)
        for statement, values in sql.user_changes(current, users):
          conn.execute(statement, values)
      except conn.IntegrityError as error:
        msg = f"Failed to synchronize users: {error}"
        raise DatabaseIntegrityError(msg) from error
      except conn.Error as error:
        msg = f"Failed to synchronize users: {error}"
        raise DatabaseError(msg) from error

  def get_users(self, *, active_only: bool = False) -> list[User]:
    """Fetch users from the database ordered by display name."""
    with closing(self._connect()) as conn, conn:
      try:
        return self._get_users(conn, active_only=active_only)
      except conn.Error as error:
        msg = f"Failed to fetch users: {error}"
        raise DatabaseError(msg) from error

  @staticmethod
  def _get_users(
    conn: "sqlite3.Connection",
    *,
    active_only: bool,
  ) -> list[User]:
    rows = conn.execute(sql.get_users(active_only=active_only))
    return [User.from_database_row(row) for row in rows]

  def add_user(self, user: User) -> None:
    """Insert a user row into the database."""
    with closing(self._connect()) as conn, conn:
      try:
        cur = conn.cursor()
        cur.execute(sql.ADD_USER, user.to_insert_values())
      except conn.IntegrityError as error:
        msg = "User with the same ID or name already exists"
        raise UserAlreadyExistsError(msg) from error
      except conn.Error as error:
        msg = f"Failed to add user: {error}"
        raise DatabaseError(msg) from error

  def set_user_active(self, user_id: str, *, active: bool) -> int:
    """Set a user's active flag and return the number of updated rows."""
    with closing(self._connect()) as conn, conn:
      try:
        cur = conn.cursor()
        cur.execute(sql.SET_USER_ACTIVE, (active, user_id))
      except conn.Error as error:
        msg = f"Failed to update user: {error}"
        raise DatabaseError(msg) from error
      if cur.rowcount == 0:
        msg = f"No user found with ID {user_id}"
        raise UserNotFoundError(msg)
      return cur.rowcount

  def get_records(self, *, active_only: bool = False) -> list[Record]:
    """Fetch records from the database ordered by ID."""
    with closing(self._connect()) as conn, conn:
      try:
        cur = conn.cursor()
        rows = cur.execute(sql.get_records(active_only=active_only)).fetchall()
      except conn.Error as error:
        msg = f"Failed to fetch records: {error}"
        raise DatabaseError(msg) from error
    return [Record.from_database_row(row) for row in rows]

  def add_records(
    self,
    records: list[Record],
    *,
    expected_balances: dict[str, int] | None = None,
  ) -> None:
    """Check any expected balances and insert records with generated IDs."""
    ids = []
    with closing(self._connect()) as conn, conn:
      try:
        if expected_balances is not None:
          # Reserve the write before reading so a second settlement waits.
          conn.execute("BEGIN IMMEDIATE")
          self._check_balances(self._get_net_balances(conn), expected_balances)
        cur = conn.cursor()
        for record in records:
          cur.execute(sql.ADD_RECORD, record.to_insert_values())
          ids.append(cur.lastrowid)
      except OverflowError as error:
        msg = "Integer exceeds the SQLite signed 64-bit range"
        raise DatabaseIntegrityError(msg) from error
      except conn.IntegrityError as error:
        msg = f"Failed to add records due to constraint violation: {error}"
        raise DatabaseIntegrityError(msg) from error
      except conn.Error as error:
        msg = f"Failed to add records: {error}"
        raise DatabaseError(msg) from error
    for record, record_id in zip(records, ids, strict=True):
      record.id = record_id

  def set_records_active(self, ids: list[int], *, active: bool) -> list[int]:
    """Return changed IDs, rolling back the batch if any record is missing."""
    changed = []
    with closing(self._connect()) as conn, conn:
      try:
        cur = conn.cursor()
        for record_id in ids:
          cur.execute(sql.SET_RECORD_ACTIVE, (active, record_id, active))
          if cur.rowcount:
            changed.append(record_id)
          elif not cur.execute(sql.RECORD_EXISTS, (record_id,)).fetchone():
            msg = "One or more records were not found"
            raise RecordNotFoundError(msg)
      except conn.Error as error:
        msg = f"Failed to update records: {error}"
        raise DatabaseError(msg) from error
    return changed

  def get_net_balances(self) -> dict[str, int]:
    """Return per-user net balances computed from active records."""
    with closing(self._connect()) as conn, conn:
      try:
        return self._get_net_balances(conn)
      except conn.Error as error:
        msg = f"Failed to fetch net balances: {error}"
        raise DatabaseError(msg) from error

  @staticmethod
  def _get_net_balances(conn: "sqlite3.Connection") -> dict[str, int]:
    rows = conn.execute(sql.GET_NET_BALANCES)
    return {row["user"]: row["balance"] for row in rows}

  def _connect(self) -> "sqlite3.Connection":
    """Create an SQLite connection configured for integrity and contention."""
    # The standalone driver is unnecessary when using Workers storage.
    import sqlite3  # noqa: PLC0415

    try:
      conn = sqlite3.connect(self._uri, uri=True, timeout=self._connect_timeout)
    except sqlite3.Error as error:
      msg = f"Failed to connect to the database at {self._uri}: {error}"
      raise DatabaseConnectionError(msg) from error
    try:
      conn.execute("PRAGMA foreign_keys = ON;")
      conn.execute(f"PRAGMA busy_timeout = {self._busy_timeout_ms};")
    except conn.Error as error:
      msg = f"Failed to configure the database at {self._uri}: {error}"
      raise DatabaseConfigurationError(msg) from error
    conn.row_factory = self._dict_factory
    return conn

  @staticmethod
  def _dict_factory(
    cursor: "sqlite3.Cursor",
    row: tuple[Any, ...],
  ) -> dict[str, Any]:
    """Convert an SQLite row tuple into a dict keyed by column name."""
    return dict(
      zip(
        [column[0] for column in cursor.description],
        row,
        strict=True,
      )
    )
