# Copyright (c) 2024 - 2026 Ruoyu Zhong
# SPDX-License-Identifier: MIT

from textwrap import dedent

from .record import RecordType

SCHEMA = (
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

ADD_USER = "INSERT INTO Users(id, name, active) VALUES(?, ?, ?)"
SET_USER_ACTIVE = "UPDATE Users SET active = ? WHERE id = ?"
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
SET_RECORD_ACTIVE = "UPDATE Records SET active = ? WHERE id = ?"
GET_NET_BALANCES = "SELECT * FROM UserBalances"


def get_users(*, active_only: bool) -> str:
  """Return the ordered users query with the requested filter."""
  query = "SELECT * FROM Users"
  if active_only:
    query += " WHERE active = TRUE"
  return query + " ORDER BY name"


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
