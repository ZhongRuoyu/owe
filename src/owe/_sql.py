# Copyright (c) 2024 - 2026 Ruoyu Zhong
# SPDX-License-Identifier: MIT

from collections.abc import Iterator
from textwrap import dedent

from .currency import Currency
from .record import RecordType
from .user import User

SCHEMA = (
  dedent("""
    CREATE TABLE IF NOT EXISTS LedgerConfig(
      id                INTEGER PRIMARY KEY CHECK(id = 1),
      currency          TEXT NOT NULL,
      currency_exponent INTEGER NOT NULL CHECK(currency_exponent >= 0)
    );
  """),
  dedent("""
    CREATE TABLE IF NOT EXISTS Users(
      id     TEXT PRIMARY KEY,
      name   TEXT UNIQUE NOT NULL,
      active BOOLEAN DEFAULT TRUE
    );
  """),
  dedent(f"""
    CREATE TABLE IF NOT EXISTS Records(
      id         INTEGER PRIMARY KEY AUTOINCREMENT,
      type       TEXT NOT NULL,
      lender     TEXT NOT NULL,
      borrower   TEXT NOT NULL,
      amount     INTEGER NOT NULL,
      created_by TEXT NOT NULL,
      created_at INTEGER NOT NULL,
      remarks    TEXT,
      active     BOOLEAN DEFAULT TRUE,
      CHECK(type IN ({", ".join(f"'{t.value}'" for t in RecordType)})),
      FOREIGN KEY(lender) REFERENCES Users(id),
      FOREIGN KEY(borrower) REFERENCES Users(id),
      CHECK(lender != borrower),
      CHECK(amount > 0)
    );
  """),
  dedent("""
    CREATE VIEW IF NOT EXISTS UserBalances AS
    WITH Deltas AS (
      SELECT
        lender AS user,
        amount AS delta
      FROM Records
      WHERE active = TRUE

      UNION ALL

      SELECT
        borrower AS user,
        -amount AS delta
      FROM Records
      WHERE active = TRUE
    )
    SELECT
      user,
      SUM(delta) AS balance
    FROM Deltas
    GROUP BY user;
  """),
)

INIT_CURRENCY = dedent("""
  INSERT INTO LedgerConfig(id, currency, currency_exponent)
  VALUES(1, ?, ?)
  ON CONFLICT(id) DO NOTHING
""")
GET_CURRENCY = "SELECT currency, currency_exponent FROM LedgerConfig"
ADD_USER = "INSERT INTO Users(id, name, active) VALUES(?, ?, ?)"
SET_USER_ACTIVE = "UPDATE Users SET active = ? WHERE id = ?"
DELETE_UNUSED_USER = dedent("""
  DELETE FROM Users
  WHERE id = ? AND NOT EXISTS (
    SELECT 1 FROM Records WHERE Users.id IN (lender, borrower, created_by)
  )
""")
UPSERT_USER = ADD_USER + dedent("""
  ON CONFLICT(id) DO UPDATE SET name = excluded.name, active = excluded.active
""")
ADD_RECORD = dedent("""
  INSERT INTO Records(
    type,
    lender,
    borrower,
    amount,
    created_by,
    created_at,
    remarks,
    active
  )
  VALUES(?, ?, ?, ?, ?, ?, ?, ?)
""")
SET_RECORD_ACTIVE = (
  "UPDATE Records SET active = ? WHERE id = ? AND active IS NOT ?"
)
RECORD_EXISTS = "SELECT 1 FROM Records WHERE id = ?"
GET_NET_BALANCES = "SELECT * FROM UserBalances"


def initialize(
  currency: Currency | None,
) -> Iterator[tuple[str, tuple[str | int, ...]]]:
  """Create the schema and set the currency only for a new ledger."""
  for statement in SCHEMA:
    yield statement, ()
  initial = currency or Currency("USD")
  yield INIT_CURRENCY, (initial.code, initial.exponent)


def get_users(*, active_only: bool) -> str:
  """Return the ordered users query with the requested filter."""
  query = "SELECT * FROM Users"
  if active_only:
    query += " WHERE active = TRUE"
  return query + " ORDER BY name"


def user_changes(
  current: list[User],
  users: list[User],
) -> Iterator[tuple[str, tuple[str | bool, ...]]]:
  """Yield changes to apply in the same transaction as the initial read."""
  pending = {user.id: user for user in users}
  for user in current:
    desired = pending.get(user.id)
    if desired is None:
      yield DELETE_UNUSED_USER, (user.id,)
      # Only users referenced by records remain after the delete.
      if user.active:
        yield SET_USER_ACTIVE, (False, user.id)
    elif desired == user:
      del pending[user.id]
    elif desired.name != user.name:
      # Free names before a swap. Each ID is unique, and SQLite compares
      # BLOBs as distinct from every text name.
      yield "UPDATE Users SET name = CAST(id AS BLOB) WHERE id = ?", (user.id,)

  for user in pending.values():
    yield UPSERT_USER, user.to_insert_values()


def get_records(*, active_only: bool, integer_text: bool = False) -> str:
  """Return the ordered records query with the requested filter."""
  if integer_text:
    query = (
      "SELECT CAST(id AS TEXT) AS id, type, lender, borrower, "
      "CAST(amount AS TEXT) AS amount, created_by, created_at, remarks, active "
      "FROM Records"
    )
  else:
    query = "SELECT * FROM Records"
  if active_only:
    query += " WHERE active = TRUE"
  return query + " ORDER BY Records.id"
