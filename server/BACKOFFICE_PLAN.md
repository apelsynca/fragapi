# Backoffice v1: single-admin dashboard

Open `/backoffice/` on the API host, sign in, and see four statistics. The server
renders every page. No separate frontend deployment, browser data requests,
internal HTTP calls, or new public JSON endpoints are needed.

## Enable the backoffice

From `server/`, generate a password hash locally (the password is prompted, not stored in shell history):

```sh
uv run python -c 'from getpass import getpass; from argon2 import PasswordHasher; print(PasswordHasher().hash(getpass("Admin password: ")))'
```

Set both deployment secrets, or put them in the untracked `server/.env` for local development:

```dotenv
FRAG_BACKOFFICE_USERNAME=operator
FRAG_BACKOFFICE_PASSWORD_HASH='paste the complete generated hash here'
```

Keep the single quotes in `.env` to preserve the dollar signs. When using a secrets manager, store the raw hash without quotes. Restart the API and visit `/backoffice/` on its host. No separate asset build is needed. The same admin can now restore spendable funds after the [balance recovery migration](BALANCE_RECOVERY.md#restore-an-account-from-backoffice). Production and sandbox require HTTPS. Behind a reverse proxy, trust forwarded client IPs only from the actual proxy. Login allows five attempts per IP and 30 overall per minute (Redis 7+).

Changing either credential and restarting all API instances invalidates prior sessions. Remove both variables and restart to disable the mount. A partial configuration or invalid hash stops startup.

## Dashboard contract

Show **Today (UTC)** and **All time** side by side, stacking on mobile. Show the
UTC date and time the numbers were calculated, plus a sign-out button. A normal
page reload refreshes the numbers.

| Card | Calculation |
| --- | --- |
| Volume today | Sum `Transaction.amount` for rows created today. |
| All-time volume | Sum `Transaction.amount` across all rows. |
| New users today | Count `User` rows created today. |
| Total users | Count all `User` rows. |

- Compute UTC midnight and the next midnight once per request. Filter `created_at` using `[start, end)`. Today is the current partial day, not the last 24 hours or yesterday's completed notification period.
- Match `transactions_log_daily_stats` in `src/transaction/tasks.py`: volume includes fees and counts created transactions, including unsent rows. This is **not** confirmed settlement volume. Do not copy the `sent_at` filter from `src/stats/service.py`, which measures different quantities.
- Daily users means registrations, not distinct buyers. Use explicit card labels so the distinction is visible.
- Display volume in GRAM to two decimals and counts as integers. Empty tables yield `0.00 GRAM` and `0`, not missing values.

## Implementation order

### 1. Mount the HTML application

- Create `src/backoffice/app.py` with `create_backoffice_app()`. In `src/app.py:create_app()`, mount it at `/backoffice` with the name `backoffice`. Disable the child app's OpenAPI, Swagger and ReDoc routes. Leave the main API schema unchanged.
- Reuse the parent application's request state through `get_db_session` and `get_redis`. Do not start another lifespan, database pool, or Redis client. Verify the parent auth and rate-limit middleware allow normal HTML navigation without API credentials.
- Add Jinja2 and form parsing support to the server dependencies. Put autoescaped templates under `src/backoffice/templates/` and local CSS under `static/`. Generate links with named routes so they respect the mount prefix.
- Use shadcn-style Jinja macros for cards, inputs and buttons: neutral colors, subtle borders, visible focus states and tabular numbers. Plain CSS is enough for v1; no React runtime, CDN or JS build step. Include templates and styles in the server image.

### 2. Authenticate one administrator

Configure `BACKOFFICE_USERNAME` and `BACKOFFICE_PASSWORD_HASH` in `src/config.py` through deployment secrets. Use Argon2id (e.g. `argon2-cffi`), verify off the event loop, and document offline hash generation. No default password or admin table. Leave the mount disabled if neither setting is supplied; reject partial or invalid configuration.

| Route relative to mount | Behavior |
| --- | --- |
| `GET /login` | Render a labeled username/password form with CSRF token. |
| `POST /login` | Validate CSRF, throttle attempts, verify credentials, rotate the session ID and redirect with `303` to the dashboard. Use one generic error for invalid credentials. |
| `GET /` | Require an admin session **before** querying stats. Otherwise redirect to login. |
| `POST /logout` | Validate CSRF, revoke the Redis session, clear the cookie and redirect to login. |

Keep login routes public and place the dashboard and future admin pages on a router with a shared `require_admin` dependency. API tokens and Telegram identities never grant admin access.

- Store opaque, cryptographically random session IDs in an `HttpOnly`, `SameSite=Lax`, host-only cookie scoped to `/backoffice`, with `Secure` over production HTTPS. Use a short-lived anonymous session for login CSRF and a fresh authenticated session with an eight-hour absolute Redis TTL. Invalidate existing sessions on credential rotation.
- Namespace Redis keys separately from API auth. Throttle login by trusted client IP and apply an overall limit. Fail closed if session storage is unavailable. Never log credentials, form bodies, cookies or tokens.
- Return `Cache-Control: no-store` on HTML responses. Disallow framing and restrict assets and form submissions to the same origin.

### 3. Render the statistics

In `src/backoffice/stats.py`, return a typed snapshot from two SQLAlchemy aggregate queries: one for transactions and one for users. Select the all-time aggregate and its daily `FILTER` together per table. Coalesce empty sums to zero. Avoid joining the tables or loading individual records. Pass the snapshot directly to `dashboard.html`.

Start with uncached reads for one admin. Measure on representative data because all-time volume scans transaction history. If needed, cache the snapshot in Redis for up to 60 seconds with the UTC date in the key and preserve the original calculation timestamp.

## Acceptance checks

- [ ] Exercise the mounted app on the API host: redirects, forms, CSS and logout work under `/backoffice/`; public API routes and OpenAPI remain unchanged.
- [ ] Test absent configuration, invalid credentials, throttling, rejected CSRF tokens, expired and revoked sessions, Redis failure, and denial with only an API token. Unauthenticated requests never run dashboard queries.
- [ ] Test empty data, UTC midnight boundaries, multiple purchases per user, unsent transactions and users without purchases. Compare a fixed day's totals with the daily notification for that date.
- [ ] With JavaScript disabled, sign in, read all four cards on desktop and mobile, refresh and sign out. Verify no data API calls and no access after logout.

Out of scope: registration, multiple roles, account management, write actions, charts, date filters and client rankings. No database migration is expected for v1.
