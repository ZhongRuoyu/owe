# Owe

Owe is a simple web application for splitting bills and tracking who owes whom
how much.

## Overview

Owe lets a group of users record debts and payments between each other.
The overview shows recent activity and the fewest transfers needed to settle
the group.
On desktop, each person's balance appears below the transfers.
On smaller screens, select the people count in the header to see balances.
Use **Add record** to split an expense or record a payment.
After a transfer, choose **Mark paid** or tap the row if it shows a chevron,
then confirm to record the payment in Owe.
Owe does not move money.
Use **View all** to cancel or restore records.

Core concepts:

- Users - participants identified by string ID.
- Records - individual transactions of type `DEBT` (someone owes money) or
  `PAYMENT` (money has been physically transferred).
  Records can be cancelled (invalidated) if entered by mistake.
- Summary - the net balances across all active records, reduced to the minimum
  number of settlement transactions.

## Settlement algorithm

Owe computes summaries by first reducing all active records to each user's net
balance.
Users with zero balance are ignored.
For the remaining users, the exact minimum-transfer settlement problem is
[NP-hard](https://math.stackexchange.com/questions/339148).
It is commonly known as the optimal account balancing problem.

Owe uses an exact bitmask dynamic programming algorithm over zero-sum subsets:

1. Precompute the sum of every subset of nonzero balances.
2. Partition the users into the maximum possible number of disjoint zero-sum
   groups.
3. Settle each zero-sum group independently.

The reason this minimizes transfers is that a zero-sum subset of $k$ nonzero
balances can always be settled in exactly $k−1$ transfers, and cannot use fewer.
If there are $n$ users with nonzero balances, the total number of transactions
is minimized by partitioning them into the largest possible collection of
disjoint zero-sum subsets, giving a minimum of $n−k_\text{max}$ transfers, where
$k_\text{max}$ is the number of subsets in the optimal partition.

This exact algorithm has exponential worst-case cost in the number of users
with nonzero balances, so it is intended for typical small group bill splitting
rather than very large accounting ledgers.

## Requirements

Standalone deployments require Python 3.11 or later and use SQLite locally.
On Cloudflare Workers, Owe stores the ledger in a SQLite-backed Durable Object.

For development, [uv](https://github.com/astral-sh/uv) is recommended but
pip can also be used.

## Setup

Owe is available on PyPI as [`owe`](https://pypi.org/project/owe/), and as a
Homebrew formula `zhongruoyu/tap/owe`.
You can get started as follows:

```sh
# With uv
uv tool install owe
# Or run directly with uvx
uvx owe --version

# With pip
pip install owe

# With Homebrew
brew install zhongruoyu/tap/owe
```

Docker images are available on Docker Hub as
[`zhongruoyu/owe`](https://hub.docker.com/r/zhongruoyu/owe),
and on GitHub Container Registry as
[`ghcr.io/zhongruoyu/owe`](https://ghcr.io/zhongruoyu/owe).
The `latest` and named `v<version>` tags track the stable releases,
and the `main` tag tracks the latest commit on the main branch.
The following command lists records in an existing `owe.db` file.

```sh
docker run --rm -v "$PWD/owe.db":/owe.db zhongruoyu/owe owe record list
```

## Command-line interface

Use `owe` to manage users and records in a local SQLite database.

- `owe --version`:
  Show the installed version and exit.
- `owe [--database <path>] database init`:
  Create the database and any missing tables and views.
- `owe [--database <path>] user list [--active] [--format <format>]`:
  List all users, or only active users if `--active` is specified.
- `owe [--database <path>] user add <id> <name>`:
  Add a user with the given ID and name.
- `owe [--database <path>] user <activate|deactivate> <id>`:
  Activate or deactivate the user with the given ID.
- `owe [--database <path>] record list [--active] [--format <format>]`:
  List all records, or only active records if `--active` is specified.
- `owe [--database <path>] record add [options...] [--format <format>]`:
  Add a record with the specified options and list the created records.
  Options:
  - `--type <DEBT|PAYMENT>`: Type of the record (required).
  - `--lender <id>`: ID of the lender (required).
  - `--borrower <id>`: ID of the borrower (required).
    Pass multiple `--borrower` for multiple distinct borrowers.
    The lender may be included for self-share splitting, but at least one
    borrower must differ from the lender.
  - `--amount <amount>`: Total in currency units (e.g. `12.34`, required).
    Owe splits it evenly, rounding each share up to the nearest cent.
  - `--created-by <id>`: ID of the user creating the record (required).
  - `--remarks <remarks>`: Optional remarks for the record.
- `owe [--database <path>] record <activate|cancel> --id <id> [--id <id> ...]`:
  Update the status of records with the given IDs to active or inactive.
- `owe [--database <path>] record summary [--format <format>]`:
  Show the summary of settlements.

The `--database` option defaults to `OWE_DATABASE` or, if unset, `owe.db` in
the current directory.
`--format` accepts `table` (default) or `json`, both with amounts in cents.
`record list` and `record add` also accept `csv`, which uses decimal amounts.

## Web server

Owe provides a REST API and an optional web interface for managing records.
You can run it with an ASGI server, in Docker, or on Cloudflare Workers.

Run the standalone server with uv and [Uvicorn](https://uvicorn.dev/).

```sh
uvx --with owe uvicorn --factory owe.app:create_app
```

Alternatively, install Owe and Uvicorn with pip.

```sh
pip install owe uvicorn
uvicorn --factory owe.app:create_app
```

Note that the server does not handle authentication or authorization by itself,
so it is strongly recommended to run it in a trusted environment (e.g. behind a
reverse proxy with access control or in a trusted local network) to prevent
unauthorized access.

### Telegram notifications

Owe also supports sending notifications on record creation and alteration to a
Telegram chat.
To enable this, a Telegram bot must be created and added to the target chat, and
the bot token and chat ID must be set in the environment, as described in the
next section.

### Environment variables

The application can be configured with the following environment variables:

- `OWE_URL_PREFIX`: URL prefix for all endpoints (e.g. `/owe`).
  Default: unset.
- `OWE_API_ONLY`: If set to a non-empty value (e.g. `true`), the server will
  serve the API at the specified URL prefix without the web user interface;
  if unset, the server will serve a web user interface at the URL prefix, and
  the API will be available under the `/api` subpath of the URL prefix.
  For Workers, also configure assets as described
  [below](#running-the-web-server-on-cloudflare-workers).
  Default: unset (i.e. serve the web UI).
- `OWE_LOG_LEVEL`: Python logging level (`DEBUG`, `INFO`, `WARNING`, `ERROR`,
  `CRITICAL`).
  Default: `INFO`.
- `OWE_DATABASE`: Path to the SQLite database file (standalone only).
  Default: `owe.db`.
- `OWE_USERS`: Complete user list as a JSON object keyed by user ID, e.g.
  `{"alice":{"name":"Alice"},"bob":{"name":"Bob","active":false}}`.
  At server startup, this list overrides manual changes to users.
  Users must have unique names and are active by default.
  Omitted users are deleted unless a record references them, in which case
  they are deactivated.
  Use `{}` to clear the active list.
  Leave the variable unset or empty to manage users manually.
- `OWE_CURRENCY`: ISO 4217 currency code displayed in the UI.
  Default: `USD`.
- `OWE_REQUEST_ID_HEADER`: HTTP header to trust for the authenticated user's ID,
  to be used as the creator of records.
  When run behind Cloudflare Access, this can be set to
  `CF-Access-Authenticated-User-Email` so that the application can identify the
  user by their email address.
  When unset, the remote IP address will be used to identify the user instead.
  Default: unset.
- `OWE_CLIENT_IP_HEADER`: HTTP header a trusted proxy overwrites with the
  client IP address.
  It takes precedence over `X-Forwarded-For` when no user ID is present.
  The standalone default is unset.
  The Worker configuration sets it to `CF-Connecting-IP`.
- `OWE_TRUST_PROXY`: Whether to trust the `X-Forwarded-For` header for the
  remote IP address.
  This should be set to a non-empty value (e.g., `true`) when running behind a
  reverse proxy that sets this header, and unset otherwise, to prevent IP
  spoofing.
  Default: unset (i.e. do not trust the header).
- `OWE_TELEGRAM_BOT_TOKEN`: Telegram bot token for notifications.
  Default: unset.
- `OWE_TELEGRAM_CHAT_ID`: Telegram chat ID for notifications.
  Default: unset.

### API Endpoints

The paths below assume the default configuration.
`POST` and `PATCH` requests require `Content-Type: application/json`.
API amounts are in integer cents (e.g. `1234` for `12.34`).

- `GET /api/config`: Get application configuration (e.g. currency).
- `GET /api/users`: List active users.
- `GET /api/records`: List all active and inactive records.
- `POST /api/records`: Create one or more records.
  - `type`: "DEBT" or "PAYMENT"
  - `lender`: ID of an active user
  - `borrowers`: nonempty list of distinct active user IDs.
    The lender may be included for self-share splitting, but at least one
    borrower must differ from the lender.
  - `amount`: positive total amount split evenly among borrowers, with each
    share rounded up to the nearest cent
  - `remarks`: optional remarks for the record
  - `expected_balances`: optional map of user IDs to signed net balances in
    cents (positive for creditors, negative for debtors).
    Omitted users have an expected balance of zero.
    If the balances have changed, the server returns `409 Conflict` without
    adding records.
- `PATCH /api/records/status`: Update the status of records.
  The response lists the records this request changed in `changed_ids`.
  Each ID appears once, in request order.
  If any ID is missing, the server returns `404 Not Found` and rolls back
  the entire batch.
  - `ids`: nonempty list of record IDs to update
  - `active`: boolean indicating whether the records should be active or
    inactive
- `GET /api/summary`:
  Get the minimum set of settlement transactions.

### Running the web server with Docker

The Docker image starts Uvicorn on port 8000 by default.

```sh
docker run -d -p 8000:8000 -v "$PWD/owe.db":/owe.db zhongruoyu/owe
```

### Running the web server on Cloudflare Workers

The Worker serves the same web UI and API as the standalone server.
Configure the hostname in [wrangler.toml](wrangler.toml) and protect it
with a service such as
[Cloudflare Access](https://www.cloudflare.com/products/access/).
Use Worker variables and secrets for the
[application settings](#environment-variables).

The first API request initializes the ledger.
Set `OWE_USERS` in `.dev.vars` locally or in the deployed Worker's settings.
If `OWE_USERS` is unset or empty, manage users on the deployed Worker through
[Durable Objects Data Studio](https://developers.cloudflare.com/durable-objects/observability/data-studio/)
in the `default` object of the `LedgerDurableObject` namespace.

For a deployment under a URL prefix, set
[`assets.base_path`](https://developers.cloudflare.com/workers/static-assets/routing/advanced/serving-a-subdirectory/)
to match `OWE_URL_PREFIX`.
For an API-only deployment, omit the `[assets]` section and set
`OWE_API_ONLY = "1"` under `[vars]`.

With uv and Node.js installed, run either command from the repository root.

```sh
# Run locally
uvx --from workers-py pywrangler dev --local

# Deploy to Cloudflare
uvx --from workers-py pywrangler deploy
```

## License

This project is licensed under the MIT License.
See the [LICENSE](LICENSE) file for details.
