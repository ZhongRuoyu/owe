# Copyright (c) 2026 Ruoyu Zhong
# SPDX-License-Identifier: MIT

from functools import cached_property
from http import HTTPMethod, HTTPStatus
from urllib.parse import urlsplit

from starlette.applications import Starlette
from workers import (
  DurableObject,
  Request,
  Response,
  WorkerEntrypoint,
  asgi,
  fetch,
  wait_until,
)

from owe.app import build_app
from owe.app.config import load_config, url_prefix
from owe.durable_object_database import DurableObjectDatabase


async def _post_telegram(url: str, body: str) -> bytes | None:
  """Send a Telegram request through the Worker's Fetch API."""
  response = await fetch(
    url,
    method=HTTPMethod.POST,
    headers={"Content-Type": "application/json"},
    body=body,
    redirect="manual",
  )
  return await response.bytes() if response.ok else None


class LedgerDurableObject(DurableObject):
  """Run the shared API alongside its persistent SQLite database."""

  @cached_property
  def _app(self) -> Starlette:
    config = load_config(get=lambda name: getattr(self.env, name, None))
    db = DurableObjectDatabase(self.ctx.storage)
    return build_app(
      config,
      db,
      serve_static=False,
      telegram_post=_post_telegram,
      wait_until=wait_until,
    )

  async def fetch(self, request: Request) -> Response:
    """Serve an API request with the services for this ledger."""
    return Response(await asgi.fetch(self._app, request, self.env))


class Default(WorkerEntrypoint):
  """Route API requests to the shared ledger."""

  async def fetch(self, request: Request) -> Response:
    """Forward requests under the configured API prefix."""
    path = urlsplit(request.url).path
    prefix = url_prefix(getattr(self.env, "OWE_URL_PREFIX", None))
    api_prefix = (
      prefix if getattr(self.env, "OWE_API_ONLY", "") else f"{prefix}/api"
    )
    if path != api_prefix and not path.startswith(api_prefix + "/"):
      return Response(status=HTTPStatus.NOT_FOUND)
    return await self.env.LEDGER.getByName("default").fetch(request)
