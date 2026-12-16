# Copyright (c) 2024 - 2026 Ruoyu Zhong
# SPDX-License-Identifier: MIT

from abc import ABC, abstractmethod
from collections import Counter

from .currency import Currency
from .record import Record
from .user import User

__all__ = [
  "BalanceConflictError",
  "Database",
  "DatabaseConfigurationError",
  "DatabaseConnectionError",
  "DatabaseError",
  "DatabaseInitializationError",
  "DatabaseIntegrityError",
  "RecordNotFoundError",
  "UserAlreadyExistsError",
  "UserNotFoundError",
]


class DatabaseError(Exception):
  """Base exception type for Owe database errors."""


class BalanceConflictError(DatabaseError):
  """The current balances no longer match the submitted settlement plan."""


class DatabaseConnectionError(DatabaseError):
  """An exception raised when a database connection cannot be established."""


class DatabaseInitializationError(DatabaseError):
  """An exception raised when the database cannot be initialized."""


class DatabaseConfigurationError(DatabaseError):
  """An exception raised when the database cannot be configured."""


class DatabaseIntegrityError(DatabaseError):
  """An exception raised when a database integrity constraint is violated."""


class UserAlreadyExistsError(DatabaseIntegrityError):
  """An exception raised when a user already exists in the database."""


class UserNotFoundError(DatabaseIntegrityError):
  """An exception raised when a user is not found in the database."""


class RecordNotFoundError(DatabaseIntegrityError):
  """An exception raised when a record is not found in the database."""


class Database(ABC):
  """Abstract database backend for managing users and records."""

  @abstractmethod
  def init(self, *, currency: Currency | None = None) -> None:
    """Initialize the ledger or check its currency if already initialized."""

  @abstractmethod
  def get_currency(self) -> Currency:
    """Return the currency and exponent stored in the ledger."""

  @staticmethod
  def _stored_currency(code: str, exponent: int) -> Currency:
    try:
      return Currency(code, exponent=exponent)
    except ValueError as error:
      raise DatabaseConfigurationError(str(error)) from error

  @staticmethod
  def _verify_currency(actual: Currency, expected: Currency | None) -> None:
    # The ISO exponent may have changed since ledger creation. The stored
    # exponent still determines the value of every existing amount.
    if expected is not None and actual.code != expected.code:
      msg = (
        f"Database currency is {actual.code}, but {expected.code} was requested"
      )
      raise DatabaseConfigurationError(msg)

  @abstractmethod
  def sync_users(self, users: list[User]) -> None:
    """Apply the full user list atomically, retaining historical users."""

  @abstractmethod
  def get_users(self, *, active_only: bool = False) -> list[User]:
    """Fetch users from the database ordered by display name."""

  @abstractmethod
  def add_user(self, user: User) -> None:
    """Insert a user row into the database."""

  @abstractmethod
  def set_user_active(self, user_id: str, *, active: bool) -> int:
    """Set a user's active flag and return the number of updated rows."""

  @abstractmethod
  def get_records(self, *, active_only: bool = False) -> list[Record]:
    """Fetch records from the database ordered by ID."""

  @abstractmethod
  def add_records(
    self,
    records: list[Record],
    *,
    expected_balances: dict[str, int] | None = None,
  ) -> None:
    """Check any expected balances and insert the batch in one transaction."""

  @staticmethod
  def _check_balances(actual: dict[str, int], expected: dict[str, int]) -> None:
    # A settled user may be absent from either the SQL view or the plan.
    # Counter equality treats missing keys as zero, including for signed sums.
    if Counter(actual) != Counter(expected):
      msg = "Balances changed. Review the updated settlement plan."
      raise BalanceConflictError(msg)

  @abstractmethod
  def set_records_active(self, ids: list[int], *, active: bool) -> list[int]:
    """Update a batch atomically and return only IDs whose status changed."""

  @abstractmethod
  def get_net_balances(self) -> dict[str, int]:
    """Return per-user net balances computed from active records."""
