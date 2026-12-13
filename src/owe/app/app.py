# Copyright (c) 2024 - 2026 Ruoyu Zhong
# SPDX-License-Identifier: MIT

import logging
from pathlib import Path

from starlette.applications import Starlette
from starlette.middleware.cors import CORSMiddleware
from starlette.staticfiles import StaticFiles

from owe import Database, SqliteDatabase

from .api import API
from .config import Config, load_config
from .redacting_filter import RedactingFilter
from .telegram_announcer import TelegramAnnouncer, TelegramPost, WaitUntil


def create_app() -> Starlette:
  """Create the standalone ASGI application from environment settings."""
  config = load_config()
  database = SqliteDatabase(config.database_path, create=True)
  return build_app(config, database)


def build_app(
  config: Config,
  database: Database,
  *,
  serve_static: bool = True,
  telegram_post: TelegramPost | None = None,
  wait_until: WaitUntil | None = None,
) -> Starlette:
  """Initialize a database and serve the API with optional local assets."""
  logging.basicConfig(
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    level=getattr(logging, config.log_level, logging.INFO),
  )
  if config.telegram_bot_token:
    redacting_filter = RedactingFilter(config.telegram_bot_token)
    for handler in logging.getLogger().handlers:
      handler.addFilter(redacting_filter)

  database.init()
  if config.users is not None:
    database.sync_users(config.users)
  announcer = TelegramAnnouncer.from_config(
    config, post=telegram_post, wait_until=wait_until
  )
  api = API(config, database, announcer)
  app = Starlette()
  if config.api_only:
    app.mount(config.url_prefix, api)
    app.add_middleware(
      CORSMiddleware,
      allow_origins=["*"],
      allow_methods=["*"],
      allow_headers=["*"],
    )
  else:
    app.mount(f"{config.url_prefix}/api", api)
    if serve_static:
      directory = Path(__file__).resolve().parent / "static"
      app.mount(config.url_prefix, StaticFiles(directory=directory, html=True))
  return app
