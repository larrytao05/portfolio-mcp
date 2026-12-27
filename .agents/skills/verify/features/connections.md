# Connections

Use a fresh fixture run. **Refresh portfolio** discovers its fictional accounts;
**Connections** in Primary navigation opens the account controls. Live provider
setup and portal authentication require separate evidence, never real credentials
in this workflow.

1. Under **Add a connection**, confirm every option is listed before any click:
   Alpaca paper, Charles Schwab, Fidelity, Sample accounts, Other brokerages and
   CSV import. Each shows **Access** and **Setup** separately; an unavailable
   option states why and its next step in plain text, with no hover and no form.
   Under **Your connections**, confirm each account has its own label, the
   missing-account-number message (no masked number is shown), last sync time,
   connection state, inclusion state and trading permission. Save a nickname,
   check it survives reload and reconnect, and that clearing it restores the
   broker name. Fixture value appears only in **Sample data**, never in
   **Real portfolio** or **Paper desk**. Real accounts sit under **Real accounts**, show no
   **Enable trading** button, and the API answers 422 to an attempt to enable
   trading on one.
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
5. A fixture run has no `CREDENTIAL_ENCRYPTION_KEY`, so **Alpaca paper** shows
   **Setup: Needs setup** with the reason and shows no key form. A `--paper` run shows the
   linked account with a **Paper** badge; key text never appears in the page, URL,
   storage or network responses.
   On a `--snaptrade-setup` run, Charles Schwab and Fidelity start as **Needs
   setup** and **SnapTrade setup** shows a two-field form. A wrong client ID is
   refused and saves nothing. The fictional client ID turns both brokerages to
   **Ready** with no restart, the fields clear, and key text never appears in
   the page, URL, storage or network responses.
6. On **Overview**, **Real portfolio** and **Paper desk** are separate views
   (`/api/overview?scope=real|paper`); an account's value appears in exactly one.
   Fixture accounts count as sample accounts in the real view.
7. Open another page and click **Connections** again; verify the page returns.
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
