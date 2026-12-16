# Copyright (c) 2024 - 2026 Ruoyu Zhong
# SPDX-License-Identifier: MIT

import logging
from collections.abc import Mapping
from html import escape
from typing import TypeVar

from pydantic import BaseModel, ValidationError
from starlette import status
from starlette.applications import Starlette
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool
from starlette.endpoints import HTTPEndpoint
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from owe import (
  AggregatedRecord,
  BalanceConflictError,
  Database,
  DatabaseError,
  Ledger,
  RecordNotFoundError,
)

from .config import Config
from .schema import (
  AddRecordsRequest,
  AddRecordsResponse,
  ErrorResponse,
  GetConfigResponse,
  GetRecordsResponse,
  GetSummaryResponse,
  GetUsersResponse,
  SetRecordsActiveRequest,
  SetRecordsActiveResponse,
  SummaryTransaction,
  User,
)
from .telegram_announcer import TelegramAnnouncer, TelegramPost, WaitUntil

logger = logging.getLogger(__name__)

_ModelT = TypeVar("_ModelT", bound=BaseModel)


async def _parse_request(request: Request, model: type[_ModelT]) -> _ModelT:
  """Require JSON and report the first error without echoing the payload."""
  content_type = request.headers.get("content-type", "")
  if content_type.partition(";")[0].strip().lower() != "application/json":
    raise HTTPException(
      status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
      detail="Expected Content-Type: application/json",
    )
  try:
    return model.model_validate_json(await request.body())
  except ValidationError as error:
    first = error.errors(include_input=False, include_url=False)[0]
    if first["type"] == "json_invalid":
      raise HTTPException(
        status.HTTP_400_BAD_REQUEST, detail="Invalid JSON"
      ) from None
    field = ".".join(str(item) for item in first["loc"])
    message = first["msg"]
    raise HTTPException(
      status.HTTP_422_UNPROCESSABLE_CONTENT,
      detail=f"Invalid {field}: {message}" if field else message,
    ) from None


def _json_response(
  model: BaseModel,
  *,
  status_code: int = status.HTTP_200_OK,
  headers: Mapping[str, str] | None = None,
  background: BackgroundTask | None = None,
) -> Response:
  """Serialize the API model once, using its public field names."""
  return Response(
    model.model_dump_json(by_alias=True),
    media_type="application/json",
    status_code=status_code,
    headers=headers,
    background=background,
  )


async def _api_error(request: Request, error: Exception) -> Response:
  """Report client errors as JSON and keep database details in the logs."""
  headers = None
  if isinstance(error, HTTPException):
    code = error.status_code
    message = error.detail
    headers = error.headers
  elif isinstance(error, BalanceConflictError):
    code = status.HTTP_409_CONFLICT
    message = str(error)
  elif isinstance(error, RecordNotFoundError):
    code = status.HTTP_404_NOT_FOUND
    message = str(error)
  elif isinstance(error, DatabaseError):
    logger.error(
      "Database error on %s %s",
      request.method,
      request.url.path,
      exc_info=error,
    )
    code = status.HTTP_500_INTERNAL_SERVER_ERROR
    message = "Database error"
  else:
    raise error
  return _json_response(
    ErrorResponse(error=message), status_code=code, headers=headers
  )


class API(Starlette):
  """Serve one ledger with its own configuration and notification service."""

  def __init__(
    self,
    config: Config,
    database: Database,
    *,
    telegram_post: TelegramPost | None = None,
    wait_until: WaitUntil | None = None,
  ) -> None:
    """Bind the routes and their services to this application instance."""
    super().__init__(
      routes=[
        Route("/config", ConfigEndpoint),
        Route("/users", UsersEndpoint),
        Route("/records", RecordsEndpoint),
        Route("/records/status", RecordStatusEndpoint),
        Route("/summary", SummaryEndpoint),
      ],
      exception_handlers={HTTPException: _api_error, DatabaseError: _api_error},
    )
    self.config = config
    self.ledger = Ledger(database, logger=logger)
    self.announcer = TelegramAnnouncer.from_config(
      config,
      currency=self.ledger.currency,
      post=telegram_post,
      wait_until=wait_until,
    )

  def _get_requester(self, request: Request) -> str:
    """Return requester identity from configured headers or remote address."""
    for header in (self.config.request_id_header, self.config.client_ip_header):
      if header and (value := request.headers.get(header)):
        return value

    if self.config.trust_proxy:
      forwarded = request.headers.get("X-Forwarded-For")
      if forwarded and (ip := forwarded.split(",")[0].strip()):
        return ip

    if request.client and request.client.host:
      return request.client.host

    return "unknown"

  def add_records(self, request: Request, body: AddRecordsRequest) -> Response:
    """Create an aggregated record and persist its split entries."""
    users = self.ledger.get_users(active_only=True)
    valid_ids = {user.id for user in users}
    if body.lender not in valid_ids:
      raise HTTPException(
        status.HTTP_400_BAD_REQUEST,
        detail=f"Unknown lender: {escape(body.lender)}",
      )
    if unknown := set(body.borrowers) - valid_ids:
      raise HTTPException(
        status.HTTP_400_BAD_REQUEST,
        detail=f"Unknown borrower(s): {escape(', '.join(sorted(unknown)))}",
      )

    record = AggregatedRecord(
      type=body.type,
      lender=body.lender,
      borrowers=body.borrowers,
      amount=body.amount,
      created_by=self._get_requester(request),
      remarks=body.remarks,
    )
    try:
      records = self.ledger.add_records(
        record, expected_balances=body.expected_balances
      )
    except ValueError as error:
      raise HTTPException(status.HTTP_400_BAD_REQUEST, str(error)) from None

    task = None
    if self.announcer:
      task = BackgroundTask(self.announcer.announce_records, records, users)
    return _json_response(
      AddRecordsResponse.from_records(records), background=task
    )

  def set_records_active(
    self, request: Request, body: SetRecordsActiveRequest
  ) -> Response:
    """Update the active flag for a batch of records."""
    changed = self.ledger.set_records_active(body.ids, active=body.active)

    task = None
    if self.announcer and changed:
      task = BackgroundTask(
        self.announcer.announce_record_status_change,
        self.ledger.get_records_by_ids(changed),
        self.ledger.get_users(),
        self._get_requester(request),
        active=body.active,
      )
    return _json_response(
      SetRecordsActiveResponse(success=True, changed_ids=changed),
      background=task,
    )


class ConfigEndpoint(HTTPEndpoint):
  """Expose the client-facing configuration."""

  async def get(self, request: Request) -> Response:
    """Return the configured currency."""
    api: API = request.app
    currency = api.ledger.currency
    return _json_response(
      GetConfigResponse(
        currency=currency.code, currency_exponent=currency.exponent
      )
    )


class UsersEndpoint(HTTPEndpoint):
  """List users available for new records."""

  def get(self, request: Request) -> Response:
    """Return active users."""
    api: API = request.app
    users = api.ledger.get_users(active_only=True)
    return _json_response(
      GetUsersResponse(
        success=True, users=[User.from_owe_user(user) for user in users]
      )
    )


class RecordsEndpoint(HTTPEndpoint):
  """Handle reads and writes to the records collection."""

  def get(self, request: Request) -> Response:
    """Return all records."""
    api: API = request.app
    return _json_response(
      GetRecordsResponse.from_records(api.ledger.get_records())
    )

  async def post(self, request: Request) -> Response:
    """Create records from a validated split request."""
    api: API = request.app
    body = await _parse_request(request, AddRecordsRequest)
    return await run_in_threadpool(api.add_records, request, body)


class RecordStatusEndpoint(HTTPEndpoint):
  """Manage the active status of existing records."""

  async def patch(self, request: Request) -> Response:
    """Activate or cancel the requested records as a batch."""
    api: API = request.app
    body = await _parse_request(request, SetRecordsActiveRequest)
    return await run_in_threadpool(api.set_records_active, request, body)


class SummaryEndpoint(HTTPEndpoint):
  """Summarize the ledger's outstanding debts."""

  def get(self, request: Request) -> Response:
    """Return settlement transactions computed from net balances."""
    api: API = request.app
    summary = api.ledger.get_summary()
    return _json_response(
      GetSummaryResponse(
        success=True,
        summary=[
          SummaryTransaction.from_owe_summary_transaction(item)
          for item in summary
        ],
      )
    )
