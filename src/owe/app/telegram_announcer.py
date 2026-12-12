# Copyright (c) 2024 - 2026 Ruoyu Zhong
# SPDX-License-Identifier: MIT

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from http.client import HTTPException
from typing import Self
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import HTTPRedirectHandler, Request, build_opener

from owe import Record, User

from .config import Config

logger = logging.getLogger(__name__)
WORKER_SEND_TIMEOUT = 10
STANDALONE_SEND_TIMEOUT = 5
TelegramPost = Callable[[str, str], Awaitable[bytes | None]]
WaitUntil = Callable[[asyncio.Task[None]], None]


class _NoRedirects(HTTPRedirectHandler):
  def redirect_request(self, *_args: object, **_kwargs: object) -> None:
    """Leave redirect responses to the HTTP error handler."""


def _post_standalone_sync(url: str, body: str) -> bytes | None:
  """POST to Telegram with the standard library HTTP client."""
  # The announcer supplies a fixed HTTPS origin, and redirects are disabled.
  request = Request(  # noqa: S310
    url,
    data=body.encode(),
    headers={"Content-Type": "application/json"},
    method="POST",
  )
  try:
    with build_opener(_NoRedirects()).open(
      request, timeout=STANDALONE_SEND_TIMEOUT
    ) as response:
      return response.read()
  except HTTPError as error:
    error.close()
    return None


async def _post_standalone(url: str, body: str) -> bytes | None:
  """Keep blocking network I/O off the standalone server's event loop."""
  return await asyncio.to_thread(_post_standalone_sync, url, body)


class TelegramAnnouncer:
  """Format ledger updates and deliver them using the configured transport."""

  def __init__(
    self, currency: str, send_message: Callable[[str], Awaitable[None]]
  ) -> None:
    """Use the given currency and asynchronous Telegram message sender."""
    self._currency = currency
    self._post_message = send_message

  @classmethod
  def from_config(
    cls,
    config: Config,
    *,
    post: TelegramPost | None = None,
    wait_until: WaitUntil | None = None,
  ) -> Self | None:
    """Create a sender when configured, optionally using Worker wait_until."""
    if not (config.telegram_bot_token and config.telegram_chat_id):
      return None

    token = quote(config.telegram_bot_token, safe=":")
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    chat_id = config.telegram_chat_id
    post = _post_standalone if post is None else post
    timeout = WORKER_SEND_TIMEOUT if wait_until is not None else None

    async def send(message: str) -> None:
      body = json.dumps({"chat_id": chat_id, "text": message})
      try:
        async with asyncio.timeout(timeout):
          response = await post(url, body)
        result = None if response is None else json.loads(response)
        if isinstance(result, dict) and result.get("ok") is True:
          return
      except (OSError, HTTPException, ValueError):
        # A transport or response error can include the bot token.
        pass
      logger.warning("Telegram notification failed")

    if wait_until is None:
      return cls(config.currency, send)

    async def schedule(message: str) -> None:
      # The Workers ASGI adapter waits for FastAPI's background tasks before
      # returning JSON. Register the actual send with the request lifetime.
      wait_until(asyncio.create_task(send(message)))

    return cls(config.currency, schedule)

  async def announce_records(
    self,
    records: list[Record],
    users: list[User],
  ) -> None:
    """Build and send a new-record announcement to Telegram."""
    await self._post_message(self._format_records(records, users))

  async def announce_record_status_change(
    self,
    records: list[Record],
    users: list[User],
    requester: str,
    *,
    active: bool,
  ) -> None:
    """Build and send a record-status announcement to Telegram."""
    await self._post_message(
      self._format_record_status_change(
        records,
        users,
        requester,
        active=active,
      )
    )

  def _format_records(self, records: list[Record], users: list[User]) -> str:
    """Format grouped new-record notifications for Telegram."""
    users_by_id = {user.id: user for user in users}

    records_by_creator: dict[str, list[Record]] = {}
    for record in records:
      records_by_creator.setdefault(record.created_by, []).append(record)
    records_by_creator = dict(sorted(records_by_creator.items()))

    messages = []
    for creator, creator_records in records_by_creator.items():
      creator_name = self._try_get_user_name(creator, users_by_id)
      record_count = len(creator_records)
      records_word = "record" if record_count == 1 else "records"
      message = (
        f"{record_count} new Owe {records_word} added by {creator_name}:\n"
      )
      for record in creator_records:
        message += f"- {self._record_message(record, users_by_id)}\n"
      messages.append(message)
    return "\n\n".join(messages)

  def _format_record_status_change(
    self,
    records: list[Record],
    users: list[User],
    requester: str,
    *,
    active: bool,
  ) -> str:
    """Format record status update notifications for Telegram."""
    users_by_id = {user.id: user for user in users}

    requester_name = self._try_get_user_name(requester, users_by_id)
    record_count = len(records)
    records_word = "record" if record_count == 1 else "records"
    action = "activated" if active else "canceled"
    message = (
      f"{record_count} Owe {records_word} {action} by {requester_name}:\n"
    )
    for record in records:
      message += f"- {self._record_message(record, users_by_id)}\n"
    return message

  def _record_message(
    self,
    record: Record,
    users_by_id: dict[str, User],
  ) -> str:
    """Format one record as a human-readable notification line."""
    lender = self._try_get_user_name(record.lender, users_by_id)
    borrower = self._try_get_user_name(record.borrower, users_by_id)
    amount = record.amount / 100
    message = (
      f"[{record.type.value}] {lender} -> {borrower}: "
      f"{self._currency} {amount:.2f}"
    )
    if record.remarks:
      message += f" ({record.remarks})"
    return message

  @staticmethod
  def _try_get_user_name(user_id: str, users_by_id: dict[str, User]) -> str:
    """Resolve a user ID to display name, falling back to the ID."""
    if user_id in users_by_id:
      return users_by_id[user_id].name
    return user_id
