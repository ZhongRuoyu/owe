# Copyright (c) 2024 - 2026 Ruoyu Zhong
# SPDX-License-Identifier: MIT

import os
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path


@dataclass
class Config:
  url_prefix: str
  api_only: bool
  log_level: str
  database_path: Path
  currency: str
  request_id_header: str | None
  client_ip_header: str | None
  trust_proxy: bool
  telegram_bot_token: str | None
  telegram_chat_id: str | None


def url_prefix(value: str | None) -> str:
  """Return the mount path without trailing slashes, or empty for root."""
  return (value or "").rstrip("/")


def load_config(*, get: Callable[[str], str | None] = os.getenv) -> Config:
  """Read key-value Owe settings with the designated getter."""

  def value(name: str, default: str) -> str:
    result = get(name)
    return default if result is None else result

  return Config(
    url_prefix=url_prefix(get("OWE_URL_PREFIX")),
    api_only=bool(get("OWE_API_ONLY")),
    log_level=value("OWE_LOG_LEVEL", "INFO").upper(),
    database_path=Path(value("OWE_DATABASE", "owe.db")),
    currency=value("OWE_CURRENCY", "USD"),
    request_id_header=get("OWE_REQUEST_ID_HEADER"),
    client_ip_header=get("OWE_CLIENT_IP_HEADER"),
    trust_proxy=bool(get("OWE_TRUST_PROXY")),
    telegram_bot_token=get("OWE_TELEGRAM_BOT_TOKEN"),
    telegram_chat_id=get("OWE_TELEGRAM_CHAT_ID"),
  )
