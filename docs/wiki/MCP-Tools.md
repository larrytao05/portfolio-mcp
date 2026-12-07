# MCP tools

[Wiki home](Home.md) · [Fixture setup](Getting-Started.md)

The [stdio server](../../portfolio_mcp/server.py) registers the tools below.
Account, holdings, and transaction queries use the selected portfolio
provider. Drafts, trading status, and stored orders use the local database.

## Portfolio and market data

| Tool | Inputs | Result |
| --- | --- | --- |
| `list_accounts` | None | Provider accounts. Use returned IDs with the other portfolio tools. |
| `get_holdings` | `account_id` | Provider holdings snapshot and reported valuations for the account. |
| `get_transactions` | `account_id`, `start_date`, `end_date` | Provider transactions in an inclusive date range. Use ISO dates (`YYYY-MM-DD`). |
| `search_instruments` | Optional `query` | Instrument matches from the market-data provider. |
| `get_trading_status` | None | Provider health and current account capabilities; not owner limits or codes. |

Quote and intraday requests are available through the [HTTP API](HTTP-API.md),
not as standalone MCP tools.

## Orders

| Tool | Inputs | Result |
| --- | --- | --- |
| `create_order_draft` | `account_id`, `instrument_id`, `side`, `order_type`, `quantity`, optional `limit_price` | Saves a draft for review; does not submit it. Pass numeric inputs as decimal strings. |
| `get_order_draft` | `draft_id` | Reads a saved draft. |
| `list_orders` | Optional `account_id`, `provider`, `symbol`, `state` list, `start_date`, `end_date`, `limit`, `cursor` | Lists stored orders. The limit defaults to 50 (range 1–100); reuse the returned cursor with the same filters and limit. |
| `get_order` | `order_id` | Reads a stored order. |
| `request_order_cancellation` | `order_id` | Creates a pending request for independent dashboard review; does not cancel at the broker. |
| `create_order_cancellation` | `order_id` | Alias for `request_order_cancellation`. |
| `submit_authorized_order` | `draft_id`, `code` | Uses a code issued from the dashboard for the reviewed draft, subject to final validation. |
| `cancel_authorized_order` | `cancellation_request_id`, `code` | Uses a code issued for the reviewed cancellation request and runs guarded cancellation. |

Order reads do not call execution providers to place orders. They can mark
a stranded submission as unknown when its submitting process is no longer
running. The standard MCP entry point routes execution to fixtures only;
sharing a database with the API does not make a non-fixture account executable
from MCP. See [Trading safety](Trading-Safety.md) for authorization and
reconciliation.
