# Performance

## Sub-features

- `performance-environments`: separate **Paper**, **Live** and **Fixture** sections; accounts are never combined across them. Fixture shows only when fixture accounts exist.
- `performance-chart`: daily equity line above a drawdown-from-peak area, with date inspection.
- `performance-metrics`: latest and peak equity, current and max drawdown, slippage in bps, slippage cost and filled orders measured.
- `performance-states`: no account in an environment, accounts with no daily values, incomplete days, loading and failed loads.

## Setup

Use `start --history` so the fixture accounts have 43 seeded days plus the refreshed day. An unseeded default run proves the empty states.

## How to get to it (user POV)

Click **Performance** in **Primary navigation**; it opens the collapsed **Performance** panel.

## Driving it with browser automation

1. On an unseeded, unrefreshed run confirm **No paper account is connected, so there is no paper performance yet.**, the same for live, and no Fixture section.
2. On a refreshed `--history` run confirm Paper and Live still show their empty states and **Fixture performance** names both fixture accounts.
3. Confirm the image **Fixture daily equity and drawdown** and that **Fixture performance metrics** equal the `fixture` entry of `GET /api/performance` (Latest equity `9999.95`, Peak equity `9999.95`, Current and Max drawdown `0.00%`; the history only rises).
4. Move **Inspect fixture date** with the arrow keys; the readout date, equity and drawdown must change and match the API points.
5. Confirm the note **1 day is left out because not every account reported a value.**: the partial-coverage date is neither drawn nor used for drawdown.
6. With no fills, confirm Slippage and Slippage cost say **No fills yet**, not zero, and Filled orders measured is `0`.
7. At 375×900 confirm the sections stack and the document does not widen.

## Gotchas

- `GET /api/performance` (`portfolio_mcp/desk_views.py`) is owner-only and computes equity sums, peaks and drawdown in the backend from `daily_account_values`; the browser only draws them. An account's environment is the `environment` of the connection its route points to.
- Hidden accounts and inactive connections are left out, as on the overview, and a day counts only when every remaining account in the group that has ever recorded a value reported. Slippage compares each order's executed quantity (canceled partial fills included) at its average fill price with the last quote saved on its draft; positive is a cost. Fills without a saved quote are not measured. The fixture run has no fills, and the history fixture has no drawdown, so `tests/test_desk_views.py` (paper/live separation, drawdown, slippage, incomplete days) and `PerformanceSection.test.tsx` are the evidence for those and must be labeled as such.
- Never use `--paper` or live credentials to fill the Paper or Live sections for this journey.
