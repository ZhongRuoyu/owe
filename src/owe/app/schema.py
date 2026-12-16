# Copyright (c) 2024 - 2026 Ruoyu Zhong
# SPDX-License-Identifier: MIT

import datetime as dt
from typing import Annotated, Self

from pydantic import BaseModel, Field, StrictBool, StrictInt, StrictStr

from owe import Record as OweRecord
from owe import RecordType
from owe import SummaryTransaction as OweSummaryTransaction
from owe import User as OweUser
from owe.currency import MAX_MINOR_UNITS


class User(BaseModel):
  """A user in the Owe system."""

  id: str
  name: str
  active: bool

  @staticmethod
  def from_owe_user(user: OweUser) -> "User":
    """Create an API user model from an Owe user."""
    return User(
      id=user.id,
      name=user.name,
      active=user.active,
    )


class Record(BaseModel):
  """A record in the Owe system."""

  id: int | None
  type: RecordType
  lender: str
  borrower: str
  amount: int
  created_by: str
  created_at: dt.datetime
  remarks: str | None
  active: bool

  @staticmethod
  def from_owe_record(record: OweRecord) -> "Record":
    """Create an API record model from an Owe record."""
    return Record(
      id=record.id,
      type=record.type,
      lender=record.lender,
      borrower=record.borrower,
      amount=record.amount,
      created_by=record.created_by,
      created_at=record.created_at,
      remarks=record.remarks,
      active=record.active,
    )


class SummaryTransaction(BaseModel):
  """A transaction in the summary response."""

  from_user: str = Field(..., serialization_alias="from")
  to_user: str = Field(..., serialization_alias="to")
  amount: int

  @staticmethod
  def from_owe_summary_transaction(
    transaction: OweSummaryTransaction,
  ) -> "SummaryTransaction":
    """
    Create an API summary transaction model from an Owe summary transaction.
    """
    return SummaryTransaction(
      from_user=transaction.from_user,
      to_user=transaction.to_user,
      amount=transaction.amount,
    )


class AppConfig(BaseModel):
  """Subset of app config values to expose via the API."""

  currency: str
  currency_exponent: int


class ErrorResponse(BaseModel):
  """Generic error response model."""

  success: bool = False
  error: str


class GetConfigResponse(AppConfig):
  """Response for fetching app config values."""


class GetUsersResponse(BaseModel):
  """Response for fetching active users."""

  success: bool
  users: list[User]


class GetRecordsResponse(BaseModel):
  """Response for fetching records."""

  success: bool
  records: list[Record]

  @classmethod
  def from_records(cls, records: list[OweRecord]) -> Self:
    """Build a response for a list of fetched or newly created records."""
    return cls(
      success=True,
      records=[Record.from_owe_record(record) for record in records],
    )


class AddRecordsRequest(BaseModel):
  """Request for creating records from an aggregated record."""

  type: RecordType
  lender: StrictStr
  borrowers: Annotated[list[StrictStr], Field(min_length=1)]
  amount: Annotated[StrictInt, Field(gt=0, le=MAX_MINOR_UNITS)]
  remarks: StrictStr | None = None
  expected_balances: dict[StrictStr, StrictInt] | None = None


class AddRecordsResponse(GetRecordsResponse):
  """Response for creating records from an aggregated record."""


class SetRecordsActiveRequest(BaseModel):
  """Request for batch record-status updates."""

  ids: Annotated[list[StrictInt], Field(min_length=1)]
  active: StrictBool


class SetRecordsActiveResponse(BaseModel):
  """Response for batch record-status updates."""

  success: bool
  changed_ids: list[int]


class GetSummaryResponse(BaseModel):
  """Response for fetching summary data."""

  success: bool
  summary: list[SummaryTransaction]
