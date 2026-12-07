# Getting started with fixture data

[Wiki home](Home.md)

Use fixture data for local development. The steps below do not need a
brokerage account or a `.env` file. Run commands from the repository root.

## Start the dashboard

You need uv, Python 3.12 or newer, Node.js and npm, and `lsof`. Install the
locked dependencies if they are not installed already:

```sh
uv sync --locked
npm --prefix dashboard ci
```

Use the [verification launcher](../../.agents/skills/verify/SKILL.md) rather
than starting the normal API against its default database:

```sh
python3 .agents/skills/verify/scripts/verify_dashboard.py start
```

The launcher starts FastAPI and Vite on separate loopback ports using a fresh
SQLite database, fictional portfolio and quote providers, and fake execution.
Open the printed `DASHBOARD_URL` and select **Refresh portfolio** to populate
the initially empty workspace. To start with fictional chart history, add
`--history` to `start`.

Substitute the printed run directory for `RUN_DIR`:

```sh
python3 .agents/skills/verify/scripts/verify_dashboard.py doctor RUN_DIR
python3 .agents/skills/verify/scripts/verify_dashboard.py cleanup RUN_DIR
```

`doctor` checks process ownership, API and proxy readiness, and the default
blocked trading safeguards. Run `cleanup` when finished to stop the run and
remove its scratch database; evidence is retained separately.

## Start the MCP server

Point an MCP client at `uv run python main.py` with the repository root as its
working directory. For an independent fixture-only session, use a new SQLite
path and pass these variables to the stdio child process. For example, the
equivalent shell command is:

```sh
mcp_dir="$(mktemp -d)"
PORTFOLIO_PROVIDER=fixture MARKET_DATA_PROVIDER=fixture \
  PORTFOLIO_DATABASE_URL="sqlite:///$mcp_dir/portfolio.sqlite" \
  uv run python main.py
```

The server speaks MCP over stdin and stdout, not HTTP. Try `list_accounts`
and then `get_holdings` with a returned account ID. Those tools do not require
a dashboard refresh. After stopping the server, remove the scratch directory
once you no longer need its database. To make a draft visible in a fixture
dashboard session, use that session's isolated database for both processes.

Next: [Dashboard](Dashboard.md) · [MCP tools](MCP-Tools.md) ·
[Testing and contributing](Testing-and-Contributing.md)
