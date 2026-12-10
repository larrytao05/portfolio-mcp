# Hosting: Postgres and owner login

Run these when a change touches persistence, migrations, `owner_login.py`,
`api/index.py`, `vercel.json`, or the dashboard sign-in gate.

## Both databases

SQLite remains the default suite (`uv run pytest`). Run the same suite on
Postgres with a throwaway container (needs Docker):

```sh
python3 .agents/skills/verify/scripts/postgres_suite.py -q
```

Each test's SQLite URL is mapped to its own Postgres schema. Tests marked
`sqlite_only` open the SQLite file directly and are skipped; `tests/test_postgres.py`
covers the Postgres counterparts (append-only triggers, advisory submission
locks, repeat migrations). Any other failure is a real portability bug. A new
migration must pass here before review; never point this at a hosted database.

## Runtime-only install

Vercel installs `[project] dependencies` only, never the `dev` group, so a
module the app imports from `dev` passes every other check and then fails every
hosted request with `FUNCTION_INVOCATION_FAILED`. Run this when a change adds an
import or touches `pyproject.toml`; CI runs it as `runtime-install`:

```sh
.agents/skills/verify/scripts/runtime_install_check.sh
```

It syncs a scratch environment with `--no-dev`, starts `api.index:app` on a
scratch SQLite database with fixtures and passes when `/api/auth/session`
answers.

## Owner login, local

Start FastAPI with a throwaway password and secret, never the hosted values:

```sh
PORTFOLIO_PROVIDER=fixture MARKET_DATA_PROVIDER=fixture \
PORTFOLIO_DATABASE_URL="sqlite:///$RUN_DIR/login.sqlite" \
PORTFOLIO_OWNER_PASSWORD="local-verify-password" \
PORTFOLIO_SESSION_SECRET="$(python3 -c 'import secrets; print(secrets.token_hex(32))')" \
uv run uvicorn api_main:app --port 8010
```

Point Vite at it (`DASHBOARD_API_TARGET=http://127.0.0.1:8010`) and drive the
browser:

1. The page shows only **Owner password** and **Sign in**; no portfolio data
   and no navigation. The only API request is `GET /api/auth/session`, which
   returns 200 with `authenticated: false`.
2. A wrong password shows "Incorrect password" and stays on the form.
3. The right password shows the dashboard and a **Sign out** button; reload
   keeps the session.
4. Refresh the fixture portfolio and open **Positions** first, so there is
   data to hide. **Sign out** returns to the form; the back button changes the
   address but shows only the form.
5. With `PORTFOLIO_SESSION_SECRET` unset, restart: the page shows that owner
   login is not configured and every `/api/*` call is 503.

## Hosted deployment

```sh
python3 .agents/skills/verify/scripts/hosted_login_check.py https://DEPLOYMENT_URL
```

Bind `PORTFOLIO_OWNER_PASSWORD` through secure environment injection to
include the sign-in half; without it the script proves only the closed half and
exits 2 (`BLOCKED` for sign-in). The script is read-only. Then sign in through
the browser once and confirm the dashboard loads, the Alpaca connection reads
`paper`, and a reload keeps saved data (Postgres persistence). Hosted
deployments hold `ALPACA_PAPER_*` keys only: `ALPACA_ALLOW_LIVE`,
`ALPACA_API_KEY`, `ALPACA_SECRET_KEY`, SnapTrade and Schwab variables must be
absent from the Vercel project. Do not place orders on the hosted deployment
unless the requester asks.
