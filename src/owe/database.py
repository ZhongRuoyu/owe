# Copyright (c) 2024 - 2026 Ruoyu Zhong
# SPDX-License-Identifier: MIT

from abc import ABC, abstractmethod

from .record import Record
from .user import User

__all__ = [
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
  def init(self) -> None:
    """Create database tables and views if they do not already exist."""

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
  def add_records(self, records: list[Record]) -> None:
    """Insert records and populate generated IDs on each record object."""

  @abstractmethod
  def set_records_active(self, ids: list[int], *, active: bool) -> int:
    """Set the active flag for record IDs and return affected row count."""

  @abstractmethod
  def get_net_balances(self) -> dict[str, int]:
    """Return per-user net balances computed from active records."""
