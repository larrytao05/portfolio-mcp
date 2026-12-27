from portfolio_mcp.connection_store import PAPER, AccountRoute, is_read_only
from portfolio_mcp.portfolio_records import StoredAccount


def _snaptrade_setup(can_edit: bool, owner: bool) -> tuple[str, list[str]]:
    if can_edit:
        return (
            "SnapTrade keys have not been saved yet.",
            [
                "Create a SnapTrade application and confirm it covers this brokerage.",
                "Enter its client ID and consumer key in SnapTrade setup below. "
                "They are stored encrypted and used right away; no restart is needed.",
            ],
        )
    if not owner:
        return (
            "SnapTrade is not set up on this desk.",
            ["Only the desk owner can set up SnapTrade."],
        )
    return (
        "SnapTrade is not configured on this server.",
        [
            "Set CREDENTIAL_ENCRYPTION_KEY and CREDENTIAL_ENCRYPTION_KEY_VERSION "
            "on the server and restart it once.",
            "Then enter your SnapTrade keys here; later changes need no restart.",
        ],
    )


def _option(
    option_id: str,
    name: str,
    access: str,
    summary: str,
    ready: bool,
    setup_status: str,
    reason: str | None = None,
    next_steps: list[str] | None = None,
) -> dict[str, object]:
    return {
        "id": option_id,
        "name": name,
        "access": access,
        "summary": summary,
        "available": ready,
        "setup_status": "ready" if ready else setup_status,
        "reason": None if ready else reason,
        "next_steps": [] if ready else next_steps or [],
    }


def connection_options(
    *,
    paper_linking: bool,
    snaptrade: bool,
    fixture: bool,
    snaptrade_can_edit: bool = False,
    owner: bool = True,
) -> list[dict[str, object]]:
    """Every connection type the dashboard knows about, including unavailable ones."""
    snaptrade_reason, snaptrade_steps = _snaptrade_setup(snaptrade_can_edit, owner)
    brokers = [
        _option(
            broker,
            name,
            "read_only",
            "Balances and positions through SnapTrade. No orders can be sent.",
            snaptrade,
            "needs_setup",
            snaptrade_reason,
            snaptrade_steps,
        )
        for broker, name in (("schwab", "Charles Schwab"), ("fidelity", "Fidelity"))
    ]
    return [
        _option(
            "alpaca_paper",
            "Alpaca paper",
            "paper",
            "Simulated money for testing strategies. Paper accounts stay separate.",
            paper_linking,
            "needs_setup",
            "Encrypted key storage is not configured on this server.",
            [
                "Set CREDENTIAL_ENCRYPTION_KEY and "
                "CREDENTIAL_ENCRYPTION_KEY_VERSION on the server.",
                "Restart the server; the paper key form then appears here.",
            ],
        ),
        *brokers,
        _option(
            "fixture",
            "Sample accounts",
            "sample",
            "Built-in sample data for local testing. Not a brokerage.",
            fixture,
            "needs_setup",
            "Sample accounts are only available when the server runs in fixture mode.",
            ["Start the server with PORTFOLIO_PROVIDER=fixture."],
        ),
        _option(
            "other_brokerage",
            "Other brokerages",
            "read_only",
            "Brokerages other than Schwab and Fidelity.",
            False,
            "not_supported",
            "No other brokerage has been reviewed for coverage, permissions "
            "and pricing yet.",
            ["Ask for a brokerage to be reviewed before it can be added."],
        ),
        _option(
            "csv_import",
            "CSV import",
            "manual_snapshot",
            "A manual snapshot from a brokerage export, labelled with the file date.",
            False,
            "planned",
            "CSV import is planned and not built yet.",
            ["Nothing to set up yet; this option will show as ready once built."],
        ),
    ]


def account_access(route: AccountRoute) -> str:
    if route.environment == PAPER:
        return "paper"
    return "read_only" if is_read_only(route.environment) else "sample"


def connection_summary(
    route: AccountRoute,
    stored: StoredAccount | None,
    pending_label: str = "Account awaiting refresh",
) -> dict[str, object]:
    broker_label = stored.account.label if stored else pending_label
    return {
        "account_id": route.account_id,
        "label": route.nickname or broker_label,
        "nickname": route.nickname,
        "broker_label": broker_label,
        "brokerage": stored.account.provider if stored else route.provider_route,
        # No provider supplies an account number; a broker reference is not one.
        "account_number_masked": None,
        "access": account_access(route),
        "last_synced_at": stored.source_refreshed_at.isoformat() if stored else None,
        "is_stale": stored.is_stale if stored else False,
        "connection_id": route.connection_id,
        "provider_route": route.provider_route,
        "environment": route.environment,
        "active": route.active,
        "included": route.included,
        "trade_enabled": route.trade_enabled and not is_read_only(route.environment),
        "version": route.version,
        "credential_version": route.credential_version,
        "relink_required": route.relink_required,
    }
