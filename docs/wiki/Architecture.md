# Architecture

[Wiki home](Home.md)

```mermaid
flowchart LR
    Browser["React dashboard"] -->|"HTTP /api"| API["FastAPI · api_main.py"]
    Client["MCP client"] -->|"stdio"| MCP["MCP server · main.py"]
    API --> Reads["Portfolio and market-data adapters"]
    MCP --> Reads
    API --> Store["SQLite · SQLAlchemy / Alembic"]
    MCP --> Store
    API --> Orders["Order services and trading guard"]
    MCP --> Orders
    Orders --> Store
    Orders --> Execution["Account-scoped execution"]
```

- **Dashboard**: [App.tsx](../../dashboard/src/App.tsx) loads saved data through
  TanStack Query. [The API client](../../dashboard/src/api/client.ts) calls
  FastAPI; [Vite](../../dashboard/vite.config.ts) proxies those requests in
  development.
- **HTTP backend**: [api_main.py](../../api_main.py) wires up the provider
  registry and [FastAPI routes](../../portfolio_mcp/api/app.py). A portfolio
  refresh fetches provider data and persists it. Overview and overview history
  are read models over saved data, not calls to brokerages.
- **MCP server**: [main.py](../../main.py) starts the
  [stdio tools](../../portfolio_mcp/server.py). Its account, holdings, and
  transaction tools read the selected provider directly, while draft and
  order tools use the local database.
- **Providers**: [provider.py](../../portfolio_mcp/provider.py) defines the
  provider interfaces. Portfolio reads, quotes, broker-order reads, and
  execution are separate capabilities. Configuring quotes does not by itself
  authorize execution.

The server is authoritative for portfolio totals, allocations, and coverage.
The UI should display the supplied decimal strings and coverage information,
not build its own cross-account totals.

See [Configuration](Configuration.md), [Data model](Data-Model.md), and
[Trading safety](Trading-Safety.md) for the boundaries in more detail.
