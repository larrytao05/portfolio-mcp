#!/usr/bin/env bash
# Starts the hosted entry point from an install without dev dependencies,
# which is what Vercel installs.
set -euo pipefail

cd "$(dirname "$0")/../../../.."
run_dir="$(mktemp -d)"
port="${PORT:-8019}"
export UV_PROJECT_ENVIRONMENT="$run_dir/venv"
export PORTFOLIO_DATABASE_URL="sqlite:///$run_dir/runtime.sqlite"
export PORTFOLIO_PROVIDER=fixture MARKET_DATA_PROVIDER=fixture

uv sync --locked --no-dev --quiet
# A clean environment: no brokerage, mail or owner credentials reach the app.
env -i PATH="$PATH" HOME="$HOME" \
  UV_PROJECT_ENVIRONMENT="$UV_PROJECT_ENVIRONMENT" \
  PORTFOLIO_DATABASE_URL="$PORTFOLIO_DATABASE_URL" \
  PORTFOLIO_PROVIDER=fixture MARKET_DATA_PROVIDER=fixture \
  uv run --no-sync uvicorn api.index:app --port "$port" >"$run_dir/server.log" 2>&1 &
server=$!
trap 'kill "$server" 2>/dev/null || true; rm -rf "$run_dir"' EXIT

for _ in $(seq 1 30); do
  if curl --silent --fail "http://127.0.0.1:$port/api/auth/session" >/dev/null; then
    echo "RESULT: PASS (app starts from a runtime-only install)"
    exit 0
  fi
  kill -0 "$server" 2>/dev/null || break
  sleep 1
done
cat "$run_dir/server.log"
echo "RESULT: FAIL (app did not start from a runtime-only install)"
exit 1
