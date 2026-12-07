# Trading safety

[Wiki home](Home.md) · [Fixture setup](Getting-Started.md)

Trading starts blocked: live trading is disabled, the kill switch is active,
and share and USD-notional limits are unset. Seeing an account, quote,
capability, or broker order does not grant permission to trade. The fixture
execution adapter simulates orders; the dashboard API has a guarded live
Alpaca route. The normal stdio MCP entry point executes only against fixture
routes. SnapTrade is not an execution route here, and the project does not
ship a direct Schwab execution adapter.

## From draft to execution

1. **Draft:** A draft records the proposed account, instrument, side, order
   type, quantity, and pricing context. Creating a draft does not place
   a broker order.
2. **Owner review:** Dashboard confirmation checks the reviewed draft's
   fingerprint. The MCP workflow instead requires independent dashboard
   review and a short-lived, one-time code bound to the reviewed action.
   Creating an MCP cancellation request likewise does not cancel an order.
3. **Validation at execution:** The shared guard checks that the route is
   active, included, and trading-enabled; owner settings permit the action;
   current capabilities support the order; and quantity, notional, and
   holdings checks pass. The Alpaca policy also checks current broker
   account and instrument state and available funds or shares.

The guarded Alpaca order scope is long-only US stocks and ETFs, whole
shares, market or limit orders, and DAY duration. Market orders require
a current IEX execution quote; the delayed SIP quote shown in the ticker
workspace is not a substitute.

## When the outcome is uncertain

If a submission or cancellation is pending or unknown, reconcile it
instead of attempting the action again. An unresolved cancellation can
block further trading on the account. Disconnecting a provider locally
disables its route and trading permission; it does not cancel remote
orders or revoke broker credentials.

Keep this boundary in code: API and MCP handlers should delegate order
actions to the shared services, not call execution providers directly.
See [the guard](../../portfolio_mcp/trading_safety.py),
[submission and cancellation services](../../portfolio_mcp/trading_service.py),
[broker-order cancellation](../../portfolio_mcp/cancellation_service.py),
and [Alpaca validation](../../portfolio_mcp/alpaca_trading_policy.py).
