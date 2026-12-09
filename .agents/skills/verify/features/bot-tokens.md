# Bot tokens

Run when auth, bot tokens, the route policy, or any HTTP endpoint is added or changed. Use a fixture run; never `--paper`.

```sh
python3 .agents/skills/verify/scripts/check_bot_tokens.py RUN_DIR
```

It drives the running FastAPI app over HTTP: issues one token per role, checks each role's reads, checks that order, cancel, trading-settings, connection, refresh, mandate and token-management calls return 403 for every role, revokes a token and confirms 401, then confirms every call is in `/api/bot-token-calls` without any token value. It revokes the tokens it created. Record its exit code and printed call count.

Also confirm by hand:

1. `uv run pytest tests/test_bot_tokens.py` passes. Its matrix covers every registered endpoint against every role; a new endpoint is rejected for bots until it is added to `ROUTE_SCOPES` in `portfolio_mcp/bot_tokens.py` and to the expected table in that test.
2. After the script, the dashboard common path still works unauthenticated on the fixture run (no `PORTFOLIO_OWNER_TOKEN` is set there).
3. For owner-token changes, start the API separately with `PORTFOLIO_OWNER_TOKEN` set to a throwaway value and an isolated database, and confirm `/api/accounts` returns 401 without the header and 200 with it.

Mandate routes do not exist yet; their policy is covered by the API tests only, and must be labeled as that evidence. Memo writes have their own journey in [Analyst memos](memos.md).
