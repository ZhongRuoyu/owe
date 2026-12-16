# Copyright (c) 2024 - 2026 Ruoyu Zhong
# SPDX-License-Identifier: MIT

import asyncio
import json
from http import HTTPStatus
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from starlette.testclient import TestClient

from owe import Currency, DatabaseConfigurationError, SqliteDatabase, User
from owe.app import build_app, create_app, telegram_announcer
from owe.app.config import Config, load_config
from owe.app.telegram_announcer import TelegramAnnouncer

from .test_api import make_record, record_body


def test_configured_users_on_startup(
  database_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
  """Apply the configured list on startup and leave unmanaged users alone."""
  monkeypatch.setenv("OWE_DATABASE", str(database_path))
  monkeypatch.setenv(
    "OWE_USERS",
    '{"alice":{"name":"Alice"},"bob":{"name":"Bob","active":false}}',
  )
  create_app()
  database = SqliteDatabase(database_path, create=False)
  users = [
    User("alice", "Alice"),
    User("bob", "Bob", active=False),
  ]
  assert database.get_users() == users
  monkeypatch.setenv("OWE_USERS", "")
  create_app()
  assert database.get_users() == users
  monkeypatch.delenv("OWE_USERS")
  create_app()
  assert database.get_users() == users

  config = load_config(get={"OWE_USERS": '{"bob":{"name":"Robert"}}'}.get)
  app = build_app(config, database, serve_static=False)
  with TestClient(app) as client:
    assert client.get("/api/users").json()["users"] == [
      {"id": "bob", "name": "Robert", "active": True}
    ]
  monkeypatch.setenv("OWE_USERS", "{}")
  create_app()
  assert database.get_users() == []


@pytest.mark.parametrize(
  "value",
  [
    " ",
    "{",
    "null",
    "[]",
    '{" ":{"name":"Alice"}}',
    '{"a":{}}',
    '{"a":{"name":" "}}',
    '{"a":{"name":1}}',
    '{"a":{"name":"Alice","active":"false"}}',
    '{"a":{"name":"Alice","actve":false}}',
    '{"a":{"name":"Alice","name":"Bob"}}',
    '{"a":{"name":"Alice"},"a":{"name":"Bob"}}',
    '{"a":{"name":"Alice"},"b":{"name":"Alice"}}',
  ],
)
def test_invalid_users_leave_database_unchanged(
  database_path: Path, monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
  """Reject malformed or ambiguous rosters before making any changes."""
  database = SqliteDatabase(database_path, create=True)
  database.init()
  database.add_user(User("existing", "Existing"))
  monkeypatch.setenv("OWE_DATABASE", str(database_path))
  monkeypatch.setenv("OWE_USERS", value)
  with pytest.raises(ValueError, match="OWE_USERS"):
    create_app()
  assert database.get_users() == [User("existing", "Existing")]


@pytest.mark.parametrize("code", ["", "ZZZ", "XAU"])
def test_reject_unsupported_currency(code: str) -> None:
  """Reject unknown codes and codes without a defined exponent at startup."""
  with pytest.raises(ValueError, match="Unsupported currency"):
    load_config(get={"OWE_CURRENCY": code}.get)


def test_currency_conflict_precedes_user_sync(database_path: Path) -> None:
  """A conflicting currency must prevent startup before the roster changes."""
  database = SqliteDatabase(database_path, create=True)
  initial = {"OWE_CURRENCY": "jpy", "OWE_USERS": '{"a":{"name":"Alice"}}'}
  build_app(load_config(get=initial.get), database)
  conflict = {"OWE_CURRENCY": "USD", "OWE_USERS": "{}"}
  with pytest.raises(DatabaseConfigurationError, match=r"JPY.*USD"):
    build_app(load_config(get=conflict.get), database)
  assert database.get_users() == [User("a", "Alice")]
  assert database.get_currency() == Currency("JPY")


def test_reopened_ledger_currency_for_api_and_telegram(
  database_path: Path,
) -> None:
  """Use stored precision for clients and notifications after a restart."""
  database = SqliteDatabase(database_path, create=True)
  database.init(currency=Currency("KWD"))
  config = load_config(
    get={
      "OWE_USERS": '{"alice":{"name":"Alice"},"bob":{"name":"Bob"}}',
      "OWE_TELEGRAM_BOT_TOKEN": "123:test",
      "OWE_TELEGRAM_CHAT_ID": "1",
    }.get
  )
  post = AsyncMock(return_value=b'{"ok":true}')
  reopened = SqliteDatabase(database_path, create=False)
  with TestClient(build_app(config, reopened, telegram_post=post)) as client:
    assert client.get("/api/config").json() == {
      "currency": "KWD",
      "currency_exponent": 3,
    }
    response = client.post("/api/records", json=record_body(amount=1234))
    assert response.status_code == HTTPStatus.OK
  assert post.await_args is not None
  assert "KWD 1.234" in json.loads(post.await_args.args[1])["text"]


@pytest.mark.parametrize("prefix", ["/owe", "/owe/", "/"])
def test_standalone_keeps_ui_and_isolated_app_state(
  database_path: Path, monkeypatch: pytest.MonkeyPatch, prefix: str
) -> None:
  """Keep existing apps, frontend, and CSP intact when another app is built."""
  monkeypatch.setenv("OWE_DATABASE", str(database_path))
  monkeypatch.setenv("OWE_URL_PREFIX", prefix)
  path = prefix.rstrip("/")
  monkeypatch.delenv("OWE_CURRENCY", raising=False)
  monkeypatch.delenv("OWE_USERS", raising=False)
  monkeypatch.delenv("OWE_API_ONLY", raising=False)
  monkeypatch.delenv("OWE_TELEGRAM_BOT_TOKEN", raising=False)
  full_app = create_app()
  monkeypatch.setenv("OWE_DATABASE", str(database_path.with_name("api.db")))
  monkeypatch.setenv("OWE_API_ONLY", "1")
  monkeypatch.setenv("OWE_CURRENCY", "jpy")
  with TestClient(full_app) as full, TestClient(create_app()) as api_only:
    assert full.get(f"{path}/api/config").json() == {
      "currency": "USD",
      "currency_exponent": 2,
    }
    page = full.get(f"{path}/")
    assert page.status_code == HTTPStatus.OK
    csp = page.content.index(b'<meta http-equiv="Content-Security-Policy"')
    assert csp < page.content.index(b"<link")
    assert csp < page.content.index(b"<script")
    for asset in ("ledger.css", "ledger.js"):
      assert f'="{asset}"' in page.text
      assert full.get(f"{path}/{asset}").status_code == HTTPStatus.OK
      assert api_only.get(f"{path}/{asset}").status_code == HTTPStatus.NOT_FOUND
    config = api_only.get(f"{path}/config", headers={"Origin": "https://test"})
    assert config.json() == {"currency": "JPY", "currency_exponent": 0}
    assert config.headers["Access-Control-Allow-Origin"] == "*"
    assert api_only.get(f"{path}/").status_code == HTTPStatus.NOT_FOUND


@pytest.mark.parametrize(
  ("extra_headers", "expected"),
  [
    ({}, "198.51.100.7"),
    ({"CF-Connecting-IP": "203.0.113.9"}, "203.0.113.9"),
    ({"CF-Connecting-IP": "203.0.113.9", "X-Owe-User": "alice"}, "alice"),
  ],
)
def test_worker_identity_and_external_assets(
  database_path: Path, extra_headers: dict[str, str], expected: str
) -> None:
  """Prefer identity, then client IP, then the trusted forwarded address."""
  config = load_config(
    get={
      "OWE_REQUEST_ID_HEADER": "X-Owe-User",
      "OWE_CLIENT_IP_HEADER": "CF-Connecting-IP",
      "OWE_TRUST_PROXY": "1",
    }.get
  )
  database = SqliteDatabase(database_path, create=True)
  app = build_app(config, database, serve_static=False)
  database.add_user(User(id="alice", name="Alice"))
  database.add_user(User(id="bob", name="Bob"))
  with TestClient(app) as client:
    assert client.get("/").status_code == HTTPStatus.NOT_FOUND
    response = client.post(
      "/api/records",
      json=record_body(),
      headers={
        "X-Forwarded-For": "198.51.100.7",
        **extra_headers,
      },
    )
  assert response.status_code == HTTPStatus.OK
  assert response.json()["records"][0]["created_by"] == expected


@pytest.mark.parametrize(
  ("configured_header", "expected"),
  [(None, "127.0.0.1"), ("X-Real-IP", "203.0.113.17")],
)
def test_standalone_client_ip_header(
  database_path: Path,
  monkeypatch: pytest.MonkeyPatch,
  configured_header: str | None,
  expected: str,
) -> None:
  """Only trust a client IP header configured in the standalone environment."""
  monkeypatch.setenv("OWE_DATABASE", str(database_path))
  monkeypatch.setenv("OWE_API_ONLY", "1")
  for name in (
    "OWE_USERS",
    "OWE_URL_PREFIX",
    "OWE_TRUST_PROXY",
    "OWE_REQUEST_ID_HEADER",
    "OWE_CLIENT_IP_HEADER",
    "OWE_TELEGRAM_BOT_TOKEN",
  ):
    monkeypatch.delenv(name, raising=False)
  if configured_header:
    monkeypatch.setenv("OWE_CLIENT_IP_HEADER", configured_header)
  with TestClient(create_app(), client=("127.0.0.1", 123)) as client:
    database = SqliteDatabase(database_path, create=False)
    database.add_user(User(id="alice", name="Alice"))
    database.add_user(User(id="bob", name="Bob"))
    response = client.post(
      "/records",
      json=record_body(),
      headers={
        "CF-Connecting-IP": "203.0.113.9",
        "X-Real-IP": "203.0.113.17",
        "X-Forwarded-For": "198.51.100.7",
      },
    )
  assert response.status_code == HTTPStatus.OK
  assert response.json()["records"][0]["created_by"] == expected


@pytest.fixture
def telegram_config() -> Config:
  """Use a synthetic token and explicit settings for both runtimes."""
  return load_config(
    get={
      "OWE_TELEGRAM_BOT_TOKEN": "123:test-token",
      "OWE_TELEGRAM_CHAT_ID": "1234",
      "OWE_CURRENCY": "SGD",
    }.get
  )


async def deliver_announcement(
  config: Config, post: AsyncMock, *, worker: bool
) -> None:
  """Await the send inline or complete the task registered with the Worker."""
  pending: list[asyncio.Task[None]] = []
  assert config.currency is not None
  announcer = TelegramAnnouncer.from_config(
    config,
    currency=config.currency,
    post=post,
    wait_until=pending.append if worker else None,
  )
  assert announcer is not None
  # Bound the test as well, so a regression in the send timeout fails promptly.
  async with asyncio.timeout(2):
    await announcer.announce_records([make_record()], [])
    if worker:
      assert len(pending) == 1
      post.assert_not_awaited()
      await pending[0]
    post.assert_awaited_once()


@pytest.mark.parametrize(
  "missing", ["OWE_TELEGRAM_BOT_TOKEN", "OWE_TELEGRAM_CHAT_ID"]
)
def test_telegram_disabled_without_both_settings(missing: str) -> None:
  """Incomplete configuration leaves notifications disabled."""
  settings = {"OWE_TELEGRAM_BOT_TOKEN": "123:test", "OWE_TELEGRAM_CHAT_ID": "1"}
  del settings[missing]
  config = load_config(get=settings.get)
  assert TelegramAnnouncer.from_config(config, currency=Currency("USD")) is None


@pytest.mark.parametrize("worker", [False, True], ids=["standalone", "worker"])
@pytest.mark.parametrize(
  ("code", "amount"), [("SGD", "1.00"), ("JPY", "100"), ("KWD", "0.100")]
)
def test_sends_formatted_telegram_message(
  telegram_config: Config,
  caplog: pytest.LogCaptureFixture,
  code: str,
  amount: str,
  *,
  worker: bool,
) -> None:
  """Both runtimes send the same formatted text and chat ID to Telegram."""
  telegram_config.currency = Currency(code)
  post = AsyncMock(return_value=b'{"ok":true}')
  asyncio.run(deliver_announcement(telegram_config, post, worker=worker))
  assert post.await_args is not None
  url, body = post.await_args.args
  assert url == "https://api.telegram.org/bot123:test-token/sendMessage"
  assert json.loads(body) == {
    "chat_id": "1234",
    "text": (
      "1 new Owe record added by alice:\n"
      f"- [DEBT] alice -> bob: {code} {amount}\n"
    ),
  }
  assert "Telegram notification failed" not in caplog.text


@pytest.mark.parametrize("worker", [False, True], ids=["standalone", "worker"])
def test_logs_telegram_failures_without_secrets(
  telegram_config: Config,
  caplog: pytest.LogCaptureFixture,
  *,
  worker: bool,
) -> None:
  """Transport errors containing the bot URL cannot leak the token to logs."""
  token = telegram_config.telegram_bot_token
  assert token is not None
  error = OSError(f"Failed to send to https://api.telegram.org/bot{token}")
  post = AsyncMock(side_effect=error)
  asyncio.run(deliver_announcement(telegram_config, post, worker=worker))
  assert "Telegram notification failed" in caplog.text
  assert token not in caplog.text


@pytest.mark.parametrize("response", [None, b'{"ok":false}', b"invalid JSON"])
def test_logs_unsuccessful_telegram_responses(
  telegram_config: Config,
  caplog: pytest.LogCaptureFixture,
  response: bytes | None,
) -> None:
  """Treat missing, rejected, and invalid responses as delivery failures."""
  post = AsyncMock(return_value=response)
  asyncio.run(deliver_announcement(telegram_config, post, worker=False))
  assert "Telegram notification failed" in caplog.text


def test_worker_bounds_stalled_telegram_send(
  telegram_config: Config,
  monkeypatch: pytest.MonkeyPatch,
  caplog: pytest.LogCaptureFixture,
) -> None:
  """Cancel a stalled request without failing the Worker background task."""
  monkeypatch.setattr(telegram_announcer, "WORKER_SEND_TIMEOUT", 0)
  canceled = asyncio.Event()

  async def stall(*_args: object, **_kwargs: object) -> None:
    try:
      await asyncio.Event().wait()
    finally:
      canceled.set()

  post = AsyncMock(side_effect=stall)
  asyncio.run(deliver_announcement(telegram_config, post, worker=True))
  assert canceled.is_set()
  assert "Telegram notification failed" in caplog.text
