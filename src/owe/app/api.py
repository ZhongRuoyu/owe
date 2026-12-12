# Copyright (c) 2024 - 2026 Ruoyu Zhong
# SPDX-License-Identifier: MIT

import logging
from html import escape

from fastapi import (
  APIRouter,
  BackgroundTasks,
  FastAPI,
  Request,
  Response,
  status,
)
from fastapi.responses import JSONResponse

from owe import (
  AggregatedRecord,
  Database,
  DatabaseError,
  Ledger,
  RecordNotFoundError,
  RecordType,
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
  Record,
  SetRecordsActiveRequest,
  SetRecordsActiveResponse,
  SummaryTransaction,
  User,
)
from .telegram_announcer import TelegramAnnouncer

CONFIG_STATE_KEY = "config"
LEDGER_STATE_KEY = "ledger"
TELEGRAM_ANNOUNCER_STATE_KEY = "telegram_announcer"

logger = logging.getLogger(__name__)


class AppServiceTypeError(TypeError):
  """Raised when an app-level service has an unexpected type."""


class APIError(Exception):
  """Raised for expected API errors with a specific HTTP status code."""

  status_code: int
  message: str

  def __init__(
    self,
    message: str,
    status_code: int = status.HTTP_400_BAD_REQUEST,
  ) -> None:
    super().__init__(message)
    self.message = message
    self.status_code = status_code


class APIDatabaseError(APIError):
  """Raised for expected API errors caused by database issues."""

  def __init__(self, message: str = "Database error") -> None:
    super().__init__(message, status_code=status.HTTP_500_INTERNAL_SERVER_ERROR)


def _app_config(request: Request) -> Config:
  """Return the config for the current app instance."""
  config = getattr(request.app.state, CONFIG_STATE_KEY, None)
  if not isinstance(config, Config):
    raise AppServiceTypeError
  return config


def _app_ledger(request: Request) -> Ledger:
  """Return the ledger bound to the current app instance."""
  ledger = getattr(request.app.state, LEDGER_STATE_KEY, None)
  if not isinstance(ledger, Ledger):
    raise AppServiceTypeError
  return ledger


def _app_telegram_announcer(request: Request) -> TelegramAnnouncer | None:
  """Return app-level Telegram announcer, or ``None`` when disabled."""
  announcer = getattr(request.app.state, TELEGRAM_ANNOUNCER_STATE_KEY, None)
  if announcer is None:
    return None
  if not isinstance(announcer, TelegramAnnouncer):
    raise AppServiceTypeError
  return announcer


def _get_requester(request: Request) -> str:
  """Return requester identity from configured header or remote address."""
  config = _app_config(request)

  request_id_header = config.request_id_header
  if request_id_header:
    user_id = request.headers.get(request_id_header)
    if user_id:
      return user_id

  if config.client_ip_header and (
    ip := request.headers.get(config.client_ip_header)
  ):
    return ip

  trust_proxy = config.trust_proxy
  if trust_proxy:
    x_forwarded_for = request.headers.get("X-Forwarded-For")
    if x_forwarded_for and (ip := x_forwarded_for.split(",")[0].strip()):
      return ip

  if request.client and request.client.host:
    return request.client.host

  return "unknown"


router = APIRouter()


def create_api(
  config: Config, database: Database, announcer: TelegramAnnouncer | None
) -> FastAPI:
  """Create an API instance whose services belong to this deployment."""
  api = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
  setattr(api.state, CONFIG_STATE_KEY, config)
  setattr(api.state, LEDGER_STATE_KEY, Ledger(database, logger=logger))
  setattr(api.state, TELEGRAM_ANNOUNCER_STATE_KEY, announcer)
  api.exception_handler(APIError)(api_error_handler)
  api.include_router(router)
  return api


async def api_error_handler(_request: Request, error: APIError) -> Response:
  """
  Handle expected API errors by returning the specified status code and message.
  """
  print(f"API error: {error.message} (status code: {error.status_code})")
  return JSONResponse(
    status_code=error.status_code,
    content=ErrorResponse(error=error.message).model_dump(),
  )


@router.get("/config")
async def get_config(request: Request) -> GetConfigResponse:
  """Return client-facing configuration values."""
  return GetConfigResponse(
    currency=_app_config(request).currency,
  )


@router.get("/users")
async def get_users(request: Request) -> GetUsersResponse:
  """Return active users."""
  try:
    users = _app_ledger(request).get_users(active_only=True)
  except DatabaseError:
    logger.exception("Database error in get_users")
    raise APIDatabaseError from None
  return GetUsersResponse(
    success=True,
    users=[User.from_owe_user(user) for user in users],
  )


@router.get("/records")
async def get_records(request: Request) -> GetRecordsResponse:
  """Return all records."""
  try:
    records = _app_ledger(request).get_records()
  except DatabaseError:
    logger.exception("Database error in get_records")
    raise APIDatabaseError from None
  return GetRecordsResponse(
    success=True,
    records=[Record.from_owe_record(record) for record in records],
  )


def _validate_add_records_request(
  req: AddRecordsRequest,
  valid_user_ids: set[str],
) -> str | None:
  """Validate add-record user references after model validation."""
  lender = req.lender
  borrowers = req.borrowers

  if lender not in valid_user_ids:
    return f"Unknown lender: {escape(lender)}"

  if unknown_borrowers := set(borrowers) - valid_user_ids:
    borrowers_str = escape(
      ", ".join(user_id for user_id in unknown_borrowers),
    )
    return f"Unknown borrower(s): {borrowers_str}"

  return None


@router.post("/records")
async def add_records(
  request: Request,
  body: AddRecordsRequest,
  background_tasks: BackgroundTasks,
) -> AddRecordsResponse:
  """Create an aggregated record and persist its split entries."""
  ledger = _app_ledger(request)
  try:
    users = ledger.get_users(active_only=True)
  except DatabaseError:
    logger.exception("Database error in add_records")
    raise APIDatabaseError from None

  valid_user_ids = {user.id for user in users}
  error = _validate_add_records_request(body, valid_user_ids)
  if error is not None:
    raise APIError(error, status.HTTP_400_BAD_REQUEST) from None

  record = AggregatedRecord(
    type=RecordType(body.type),
    lender=body.lender,
    borrowers=body.borrowers,
    amount=body.amount,
    created_by=_get_requester(request),
    remarks=body.remarks,
  )
  try:
    records = ledger.add_records(record)
  except ValueError as error:
    raise APIError(str(error), status.HTTP_400_BAD_REQUEST) from None
  except DatabaseError:
    logger.exception("Database error in add_records")
    raise APIDatabaseError from None

  announcer = _app_telegram_announcer(request)
  if announcer:
    background_tasks.add_task(announcer.announce_records, records, users)

  return AddRecordsResponse(
    success=True,
    records=[Record.from_owe_record(record) for record in records],
  )


@router.patch("/records/status")
async def set_records_active(
  request: Request,
  body: SetRecordsActiveRequest,
  background_tasks: BackgroundTasks,
) -> SetRecordsActiveResponse:
  """Update the active flag for a batch of records."""
  ledger = _app_ledger(request)
  try:
    ledger.set_records_active(body.ids, active=body.active)
  except RecordNotFoundError as error:
    raise APIError(str(error), status.HTTP_404_NOT_FOUND) from None
  except DatabaseError:
    logger.exception("Database error in set_records_active")
    raise APIDatabaseError from None

  announcer = _app_telegram_announcer(request)
  if announcer:
    try:
      records = ledger.get_records_by_ids(body.ids)
      users = ledger.get_users()
    except DatabaseError:
      logger.exception("Database error in set_records_active")
      raise APIDatabaseError from None

    requester = _get_requester(request)
    background_tasks.add_task(
      announcer.announce_record_status_change,
      records,
      users,
      requester,
      active=body.active,
    )

  return SetRecordsActiveResponse(success=True)


@router.get("/summary")
async def get_summary(request: Request) -> GetSummaryResponse:
  """Return settlement transactions computed from net balances."""
  try:
    result = _app_ledger(request).get_summary()
  except DatabaseError:
    logger.exception("Database error in get_summary")
    raise APIDatabaseError from None
  return GetSummaryResponse(
    success=True,
    summary=[
      SummaryTransaction.from_owe_summary_transaction(transaction)
      for transaction in result
    ],
  )
