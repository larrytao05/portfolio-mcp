# Connections

Use a fresh fixture run. **Refresh portfolio** discovers its fictional accounts;
**Connections** in Primary navigation opens the account controls. Live provider
setup and portal authentication require separate evidence, never real credentials
in this workflow.

1. Confirm each account has its own label, connection state, inclusion state and
   trading permission. Inspect configured/unconfigured provider messages.
2. **Hide account** on one fixture account. Confirm current overview and positions
   exclude it, then reload. **Include account** must restore visibility without
   restoring trading permission. Stored historical records must remain intact.
3. **Disconnect provider** opens an inline confirmation naming every affected
   account. **Cancel** leaves the connection intact. **Confirm disconnect** hides
   the affected accounts and disables their permissions; verify after reload.
4. **Reconnect** restores fixture access. Refresh and verify totals and holdings
   return, with trading permission still disabled. For SnapTrade, reconnecting at
   the provider and **Verify and restore connection** are separate required steps;
   fixture-only browser runs cannot prove the external portal journey.
5. A fixture run has no `CREDENTIAL_ENCRYPTION_KEY`, so **Alpaca paper trading**
   says linking is not configured and shows no key form. A `--paper` run shows the
   linked account with a **Paper** badge; key text never appears in the page, URL,
   storage or network responses.
6. Open another page and click **Connections** again; verify the page returns.
   Inspect desktop/mobile wrapping and browser errors. Record screenshots.

Version conflicts, remote authorization revocation, malformed/cross-account
provider responses and failed refresh retention also have API tests. Report that
evidence separately from browser actions. Local disconnect does not revoke
provider access or cancel outstanding orders.

## Connect refreshes the portfolio

On a fresh fixture run, before any refresh, confirm `/api/accounts` is empty and
Overview says "No accounts refreshed yet."; stop if it is populated. Click
**Connect fixture accounts** once and do not use **Refresh portfolio**. In the
browser network log, the connect POST returns 200 before a single successful
`POST /api/refresh`. Connections then shows both account names (not "Account
awaiting refresh"), Overview shows fresh totals, and Performance shows a Fixture
point. Report resource 404s separately from JavaScript exceptions.
