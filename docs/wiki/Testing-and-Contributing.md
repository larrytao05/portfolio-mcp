# Testing and contributing

[Wiki home](Home.md) · [Fixture setup](Getting-Started.md)

Read [AGENTS.md](../../AGENTS.md) before editing. Trace the behavior first,
keep changes focused, and add tests for the observable result and its
failure cases. Keep calculations server-side and keep provider credentials,
the normal database, and live order actions out of local verification.

## Automated checks

Run the relevant group from the repository root; changes spanning the
backend and dashboard use both. The Schwab HTTPS regression tests also
need the `openssl` executable.

**Backend** — `tests/` covers the provider interfaces, SQLite persistence,
API routes, MCP tools, and trading state transitions:

```sh
uv run ruff format --check .
uv run ruff check .
uv run pyright
uv run pytest
```

**Dashboard** — unit and component tests live alongside the features in
`dashboard/src/`:

```sh
npm --prefix dashboard run typecheck
npm --prefix dashboard run lint
npm --prefix dashboard test -- --run
npm --prefix dashboard run build
```

## Browser verification

For UI behavior, use the [project verification skill](../../.agents/skills/verify/SKILL.md)
and follow the feature-specific journeys it links to. Use the fixture
launcher to exercise the actual Vite-to-FastAPI path, record what you
observed, and clean up the run afterward. An automated pass or a
successful health request does not demonstrate that a UI journey works.
See the [evidence guide](../ui-evidence/README.md) for what to retain.

When changing a route, provider capability, or schema, update the
corresponding [wiki reference](Home.md) alongside the code.
