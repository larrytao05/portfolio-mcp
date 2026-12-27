# Configuration

[Wiki home](Home.md)

Keep credentials server-side. Do not copy values into source files, Vite
client code, terminal transcripts, screenshots, or issues. For development,
use the [fixture-only launcher](Getting-Started.md) rather than loading a
brokerage environment.

| Variable names | Purpose |
| --- | --- |
| `PORTFOLIO_PROVIDER` | Selects the MCP portfolio adapter. For the dashboard, `fixture` restricts the registry to fixtures and `alpaca` restricts it to Alpaca. Otherwise, the dashboard registers SnapTrade and Alpaca if their respective credentials are configured. |
| `MARKET_DATA_PROVIDER` | Selects the quote/search adapter independently of portfolio reads. Intraday support depends on that adapter. |
| `PORTFOLIO_DATABASE_URL` | SQLite location used by both entry points. Use a separate database for each unrelated test session. |
| `PORTFOLIO_EMERGENCY_STOP` | `on` stops new orders for every user; `off` allows them. Hosted deployments treat a missing or unrecognized value as `on`. |
| `CRON_SECRET` | Secret the `Desk jobs` GitHub Actions workflow sends as a bearer token; set the same value as a GitHub Actions repository secret and in the hosting environment. It opens `GET /api/jobs/tick` only; without it the scheduled jobs are refused on a hosted deployment. |
| `ALERT_PUSHOVER_APP_TOKEN`, `ALERT_PUSHOVER_USER_KEY` | Sends urgent desk alerts (a halted, failed or unfinished job, a tripped risk limit, a calendar outage) as high-priority Pushover notifications. Set either this pair or the email settings, not both; with neither, alerts are stored and not sent. No route or bot token can read or change these. |
| `ALERT_SMTP_HOST`, `ALERT_SMTP_USERNAME`, `ALERT_SMTP_PASSWORD`, `ALERT_EMAIL_TO` | Sends urgent desk alerts by email instead. Optional `ALERT_SMTP_PORT` (default `587` with STARTTLS; `465` uses TLS from the start) and `ALERT_EMAIL_FROM` (default: the username). |
| `SNAPTRADE_CLIENT_ID`, `SNAPTRADE_CONSUMER_KEY` | Optional server-side SnapTrade client credentials. With `CREDENTIAL_ENCRYPTION_KEY` set, the desk owner can instead enter them under **Connections → SnapTrade setup**: they are checked with SnapTrade, stored encrypted, used from the next request with no restart or redeploy, and take precedence over these variables. |
| `ALPACA_PAPER_API_KEY`, `ALPACA_PAPER_SECRET_KEY` | Server-side keys for Alpaca market data and the market calendar. They never give anyone portfolio or trading access; each user links their own paper account. |
| `CREDENTIAL_ENCRYPTION_KEY` | Base64 of 32 random bytes that encrypts each user's linked Alpaca paper keys and the owner's saved SnapTrade keys (AES-GCM). Keep it out of the database; without it, paper accounts cannot be linked or used. For rotation set `CREDENTIAL_ENCRYPTION_KEY_VERSION` and keep the old key in `CREDENTIAL_ENCRYPTION_PREVIOUS_KEY` with `CREDENTIAL_ENCRYPTION_PREVIOUS_KEY_VERSION` until every stored key has been read once. |
| `ALPACA_TRADING_BASE_URL`, `ALPACA_ALLOW_LIVE` | Defaults to `https://paper-api.alpaca.markets`. Only exact Alpaca hosts are accepted; selecting `https://api.alpaca.markets` also requires `ALPACA_ALLOW_LIVE=true`. Neither setting grants account-level trading permission. |
| `ALPACA_API_KEY`, `ALPACA_SECRET_KEY` | Server-side live credentials, used only with explicit live configuration. Do not use them for verification. |
| `SCHWAB_CLIENT_ID`, `SCHWAB_CLIENT_SECRET`, `SCHWAB_REFRESH_TOKEN`, `SCHWAB_CALLBACK_URL` | Schwab OAuth settings used for configured quotes, account mapping, and direct order reads. The callback is optional in application configuration. |
| `SSL_CERT_FILE`, `SSL_CERT_DIR` | Optional certificate-trust sources used by Schwab HTTPS transport. |
| `EXECUTION_PROVIDER`, `SCHWAB_EXECUTION_ENABLED` | Settings used in the API's Schwab readiness checks. They do not install a Schwab execution adapter or authorize a live order. |
| `DASHBOARD_API_TARGET` | Vite's development proxy target for the dashboard's HTTP requests. |

The MCP entry point constructs its selected adapters at startup. The HTTP
entry point instead registers configured dashboard sources and substitutes an
unavailable market-data provider when the chosen one cannot be configured.
For providers already connected, account inclusion and trading permission are
managed separately in the dashboard and stored locally.

Sources: [bootstrap.py](../../portfolio_mcp/bootstrap.py),
[config.py](../../portfolio_mcp/config.py),
[api_main.py](../../api_main.py),
[Schwab transport](../../portfolio_mcp/schwab_transport.py), and
[Vite configuration](../../dashboard/vite.config.ts).
