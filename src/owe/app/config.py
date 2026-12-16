# Copyright (c) 2024 - 2026 Ruoyu Zhong
# SPDX-License-Identifier: MIT

import json
import os
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated

from pydantic import BaseModel, Field, StrictBool, TypeAdapter, ValidationError

from owe import Currency, User


@dataclass
class Config:
  url_prefix: str
  api_only: bool
  log_level: str
  database_path: Path
  users: list[User] | None
  currency: Currency | None
  request_id_header: str | None
  client_ip_header: str | None
  trust_proxy: bool
  telegram_bot_token: str | None
  telegram_chat_id: str | None


_NonBlank = Annotated[str, Field(pattern=r"\S")]


class _UserConfig(BaseModel, extra="forbid"):
  name: _NonBlank
  active: StrictBool = True


def _unique_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
  """Reject duplicate IDs or fields before JSON decoding discards them."""
  result = dict(pairs)
  if len(result) != len(pairs):
    msg = "Duplicate key in OWE_USERS"
    raise ValueError(msg)
  return result


def _load_users(value: str | None) -> list[User] | None:
  """Distinguish an unmanaged ledger from an explicitly empty user list."""
  if not value:
    return None
  try:
    data = json.loads(value, object_pairs_hook=_unique_keys)
    users = TypeAdapter(dict[_NonBlank, _UserConfig]).validate_python(data)
  except json.JSONDecodeError as error:
    msg = f"Invalid JSON in OWE_USERS: {error}"
    raise ValueError(msg) from None
  except (TypeError, ValidationError):
    # Validation errors can include the full roster in startup logs.
    msg = (
      "OWE_USERS must be a JSON object mapping unique, nonblank IDs to "
      "objects with a nonblank name and an optional boolean active flag"
    )
    raise ValueError(msg) from None
  if len({user.name for user in users.values()}) != len(users):
    msg = "OWE_USERS requires unique display names"
    raise ValueError(msg)
  return [
    User(id=user_id, name=user.name, active=user.active)
    for user_id, user in users.items()
  ]


def url_prefix(value: str | None) -> str:
  """Return the mount path without trailing slashes, or empty for root."""
  return (value or "").rstrip("/")


def load_config(*, get: Callable[[str], str | None] = os.getenv) -> Config:
  """Read key-value Owe settings with the designated getter."""

  def value(name: str, default: str) -> str:
    result = get(name)
    return default if result is None else result

  currency = get("OWE_CURRENCY")
  return Config(
    url_prefix=url_prefix(get("OWE_URL_PREFIX")),
    api_only=bool(get("OWE_API_ONLY")),
    log_level=value("OWE_LOG_LEVEL", "INFO").upper(),
    database_path=Path(value("OWE_DATABASE", "owe.db")),
    users=_load_users(get("OWE_USERS")),
    currency=Currency(currency.upper()) if currency is not None else None,
    request_id_header=get("OWE_REQUEST_ID_HEADER"),
    client_ip_header=get("OWE_CLIENT_IP_HEADER"),
    trust_proxy=bool(get("OWE_TRUST_PROXY")),
    telegram_bot_token=get("OWE_TELEGRAM_BOT_TOKEN"),
    telegram_chat_id=get("OWE_TELEGRAM_CHAT_ID"),
  )
