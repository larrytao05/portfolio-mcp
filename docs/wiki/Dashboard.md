# Dashboard

[Wiki home](Home.md) · [Fixture setup](Getting-Started.md)

Select **Refresh portfolio** to load provider holdings and available
activity into the local record. Reloading the page reads the saved record;
it does not replace it with a new provider refresh.

| Section | What you can inspect |
| --- | --- |
| **Overview** | The backend's portfolio value, allocations, coverage, and daily portfolio history. |
| **Positions** and **Accounts** | Holdings across accounts or within a selected account. The same symbol can occur in more than one account. |
| **Connections** | Configured provider sources and account routes, including separate inclusion and trading controls. |
| **Activity** | Saved transactions filtered by account, provider, type, symbol, or date range. |
| **Market data** | Instrument search, quotes, and intraday candles and volume where the provider supports them. Ticker price history is separate from daily portfolio value history. |
| **Orders** | Stored order history and order audit information. Account-scoped broker reads in the ticker workspace have their own coverage and are not equivalent to local order history. |
| **Settings** and **Trade** | Safeguards, execution status, and owner review. See [Trading safety](Trading-Safety.md) before acting on an order. |

An unavailable quote or a gap in portfolio history is not a zero. The
frontend renders totals and coverage from the API and keeps order state
distinct from price and portfolio data.

For implementation details, see the [frontend guide](../../dashboard/README.md)
and the [HTTP API reference](HTTP-API.md).
