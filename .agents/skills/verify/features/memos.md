# Analyst memos

Run when `portfolio_mcp/memos.py`, the `research_theses` table, the memo schemas, or the bot-token policy changes. Use a fixture run; never `--paper`.

```sh
python3 .agents/skills/verify/scripts/check_memos.py RUN_DIR
```

It drives the running FastAPI app over HTTP: issues one token per role, confirms each role gets 403 writing another role's memo and reading memos, posts malformed and injected memos (unknown regime, out-of-range and string scores, extra `orders` fields, control characters, non-http sources, a bad thesis inside an otherwise valid batch, a future date) and confirms each returns 422 `invalid_memo`, confirms the owner cannot write a memo, and confirms nothing was stored. It then writes one valid memo per role and reads the four rows back as the owner with their exact regime, scores, earnings flags and writing token, and confirms a revoked token gets 401. It revokes the tokens it created; the four valid rows stay in the isolated database. Record its exit code and printed check count.

Also confirm:

1. `uv run pytest tests/test_memos.py tests/test_bot_tokens.py` passes. `test_memos.py` holds the full rejection table, the table's own check constraints, and the typed `MemoStore.latest_regime()` / `latest_scores()` reads that strategy code uses.
2. For schema or migration changes, run `scripts/postgres_suite.py` (see [Hosting](hosting.md)); the check constraints must hold on Postgres too.
3. Memo scores are logged only. No order, draft or trading-settings path may read `research_theses`; `rg "MemoStore|ResearchThesisRecord" portfolio_mcp` should list only `memos.py`, `schema.py` and the route registration in `api/app.py` until a strategy consumes the typed readers.

The four rows it leaves are what the dashboard's [Research](research.md) page shows; run that journey after this script when the page or `GET /api/memos` changes.
