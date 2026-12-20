# Hosting: Postgres and sign-in

Run these when a change touches persistence, migrations, `auth.py`,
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

## Sign-in, local

Use `verify_dashboard.py start --google-sign-in` (see the verify skill): it runs
the real sign-in flow against a loopback stand-in for Google. Never use the
hosted Google client values locally. Confirm `GET /api/auth/session` returns
`login_required: true`, `authenticated: false`, every other `/api/*` call is
401 `sign_in_required`, the stub owner account reaches the dashboard, the stub
other account is refused, and **Sign out** returns to the gate. With `VERCEL=1`
and no `GOOGLE_CLIENT_ID`, every call is 503 `auth_not_configured`.

## Hosted deployment

```sh
python3 .agents/skills/verify/scripts/hosted_login_check.py https://DEPLOYMENT_URL
```

The script is read-only and proves the closed half, including that the retired
password login and owner cookie open nothing. Then sign in with Google
through the browser once and confirm the dashboard loads, the Alpaca connection reads
`paper`, and a reload keeps saved data (Postgres persistence). Hosted
deployments hold `ALPACA_PAPER_*` keys only: `ALPACA_ALLOW_LIVE`,
`ALPACA_API_KEY`, `ALPACA_SECRET_KEY`, SnapTrade and Schwab variables must be
absent from the Vercel project. Do not place orders on the hosted deployment
unless the requester asks.
