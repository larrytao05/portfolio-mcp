from decimal import Decimal

import pytest
from sqlalchemy import create_engine, update

import portfolio_mcp.database as database_module
from portfolio_mcp.connection_store import ConnectionStore, ReadOnlyAccountError
from portfolio_mcp.schema import AccountRecord, ConnectionRecord
from tests.tenant_support import owner_database
from tests.test_user_trading_controls import (
    as_user,
    confirm,
    draft_order,
    ready_to_trade,
    submissions,
    trading_users,
)

ACCOUNT = "schwab-taxable-demo"


def set_environment(tmp_path, environment: str) -> None:
    engine = create_engine(
        database_module.resolve_database_url(f"sqlite:///{tmp_path / 'portfolio.db'}")
    )
    with engine.begin() as connection:
        connection.execute(update(ConnectionRecord).values(environment=environment))
    engine.dispose()


def connection_account(client) -> dict:
    accounts = client.get("/api/connections").json()["accounts"]
    return next(account for account in accounts if account["account_id"] == ACCOUNT)


def test_store_refuses_trading_on_a_real_account(tmp_path) -> None:
    store = ConnectionStore(owner_database(f"sqlite:///{tmp_path / 'portfolio.db'}"))
    store.save_connection("snaptrade:auth", "snaptrade", "live", "server_env", True)
    store.save_account_route("real", "snaptrade:auth", "upstream-1234")
    with pytest.raises(ReadOnlyAccountError):
        store.change_account_settings("real", 0, trade_enabled=True)
    route = store.account_route("real")
    assert route is not None and not route.trade_enabled
    assert store.change_account_settings("real", 0, included=False)


def test_real_account_cannot_be_enabled_or_receive_orders(tmp_path) -> None:
    client, owner, _, execution = trading_users(tmp_path, {"active": False})
    ready_to_trade(client, owner)
    approved = draft_order(client)
    set_environment(tmp_path, "live")

    summary = connection_account(client)
    assert summary["access"] == "read_only"
    assert summary["trade_enabled"] is False
    enable = client.put(
        f"/api/accounts/{ACCOUNT}/connection-settings",
        json={"trade_enabled": True, "version": summary["version"]},
    )
    assert enable.status_code == 422
    assert "read-only" in enable.json()["detail"]

    refused = client.post(
        f"/api/order-drafts/{approved['id']}/confirm",
        json={"expected_fingerprint": approved["fingerprint"], "confirmed": True},
    )
    assert refused.status_code == 422
    assert refused.json()["error"]["code"] == "account_route_unavailable"
    assert submissions(execution) == 0

    set_environment(tmp_path, "fixture")
    confirm(client, draft_order(client))
    assert submissions(execution) == 1


def test_every_connection_option_is_listed_with_its_setup_status(tmp_path) -> None:
    client, owner, _, _ = trading_users(tmp_path, {"active": False})
    as_user(client, owner)
    options = {o["id"]: o for o in client.get("/api/connections").json()["options"]}
    assert list(options) == [
        "alpaca_paper",
        "schwab",
        "fidelity",
        "fixture",
        "other_brokerage",
        "csv_import",
    ]
    assert options["fixture"]["available"] and options["fixture"]["reason"] is None
    for broker in ("schwab", "fidelity"):
        assert options[broker]["access"] == "read_only"
        assert options[broker]["setup_status"] == "needs_setup"
        assert "SnapTrade" in options[broker]["reason"]
        assert options[broker]["next_steps"]
    assert options["alpaca_paper"]["access"] == "paper"
    assert options["other_brokerage"]["setup_status"] == "not_supported"
    assert options["csv_import"]["setup_status"] == "planned"
    assert all(o["available"] or o["reason"] for o in options.values())


def test_connection_shows_masked_number_sync_time_and_stays_private(tmp_path) -> None:
    client, owner, other, _ = trading_users(tmp_path, {"active": False})
    ready_to_trade(client, owner)
    summary = connection_account(client)
    assert summary["account_number_masked"] is None
    assert not any("upstream" in key for key in summary)
    assert summary["last_synced_at"] and summary["is_stale"] is False
    assert summary["access"] == "sample"

    as_user(client, other)
    assert client.get("/api/connections").json()["accounts"] == []
    hidden = client.put(
        f"/api/accounts/{ACCOUNT}/connection-settings",
        json={"included": False, "version": summary["version"]},
    )
    assert hidden.status_code == 409
    stolen = client.put(
        f"/api/accounts/{ACCOUNT}/connection-settings",
        json={"nickname": "Mine now", "version": summary["version"]},
    )
    assert stolen.status_code == 409
    as_user(client, owner)
    assert connection_account(client)["included"] is True
    assert connection_account(client)["nickname"] is None


def test_nickname_is_a_display_name_only(tmp_path) -> None:
    client, owner, _, _ = trading_users(tmp_path, {"active": False})
    ready_to_trade(client, owner)
    before = connection_account(client)

    def rename(nickname: str | None, version: int):
        return client.put(
            f"/api/accounts/{ACCOUNT}/connection-settings",
            json={"nickname": nickname, "version": version},
        )

    assert rename("  House   fund ", before["version"]).status_code == 200
    renamed = connection_account(client)
    assert renamed["label"] == renamed["nickname"] == "House fund"
    assert renamed["broker_label"] == before["label"]
    assert renamed["account_id"] == before["account_id"]
    assert renamed["trade_enabled"] == before["trade_enabled"]
    assert rename("Stale", before["version"]).status_code == 409
    assert rename("x" * 61, renamed["version"]).status_code == 422
    assert rename("", renamed["version"]).status_code == 200
    assert connection_account(client)["label"] == before["label"]


def test_real_and_paper_totals_are_never_combined(tmp_path) -> None:
    client, owner, _, _ = trading_users(tmp_path, {"active": False})
    ready_to_trade(client, owner)

    def overview(query: str = "") -> dict:
        return client.get(f"/api/overview{query}").json()["overview"]

    everything = overview()["total_known_usd_value"]
    assert Decimal(everything) > 0
    assert overview("?scope=sample")["total_known_usd_value"] == everything
    for other in ("real", "paper"):
        assert overview(f"?scope={other}")["total_known_usd_value"] is None
        assert overview(f"?scope={other}")["accounts"] == []

    set_environment(tmp_path, "live")
    assert overview("?scope=real")["total_known_usd_value"] == everything
    assert overview()["total_known_usd_value"] == everything
    assert overview("?scope=sample")["accounts"] == []
    assert overview("?scope=paper")["accounts"] == []

    set_environment(tmp_path, "paper")
    assert overview("?scope=paper")["total_known_usd_value"] == everything
    assert overview("?scope=real")["total_known_usd_value"] is None
    assert overview("?scope=real")["accounts"] == []
    assert client.get("/api/overview/history?scope=real").json()["history"] == []
    assert client.get("/api/overview/history?scope=paper").json()["history"]
    assert client.get("/api/overview?scope=all").status_code == 422


def test_failed_sync_disconnect_and_reconnect_keep_one_account(tmp_path) -> None:
    client, owner, _, _ = trading_users(tmp_path, {"active": False})
    ready_to_trade(client, owner)
    client.put(
        f"/api/accounts/{ACCOUNT}/connection-settings",
        json={
            "nickname": "House fund",
            "version": connection_account(client)["version"],
        },
    )
    before = connection_account(client)
    value = client.get("/api/overview?scope=sample").json()["overview"]
    assert before["trade_enabled"] is True

    engine = create_engine(
        database_module.resolve_database_url(f"sqlite:///{tmp_path / 'portfolio.db'}")
    )
    with engine.begin() as connection:
        connection.execute(update(AccountRecord).values(is_stale=True))
    engine.dispose()
    stale = connection_account(client)
    assert stale["is_stale"] is True
    assert stale["last_synced_at"] == before["last_synced_at"]
    kept = client.get("/api/overview?scope=sample").json()["overview"]
    # A stale balance stays visible and labelled, and is left out of the known total.
    assert kept["total_known_usd_value"] is None
    assert [(a["market_value"], a["is_stale"]) for a in kept["accounts"]] == [
        (a["market_value"], True) for a in value["accounts"]
    ]

    connection_id = before["connection_id"]
    assert (
        client.post(f"/api/connections/{connection_id}/disconnect").status_code == 200
    )
    gone = connection_account(client)
    assert (gone["active"], gone["trade_enabled"]) == (False, False)
    assert gone["last_synced_at"] == before["last_synced_at"]
    assert client.get("/api/overview?scope=sample").json()["overview"]["accounts"] == []

    # Linking the same provider again restores the same accounts, never a second copy.
    assert client.post("/api/connections/fixture").status_code == 200
    accounts = client.get("/api/connections").json()["accounts"]
    assert len(accounts) == len({account["account_id"] for account in accounts})
    assert [a["account_id"] for a in accounts].count(ACCOUNT) == 1
    back = connection_account(client)
    assert (back["active"], back["trade_enabled"]) == (True, False)
    assert back["nickname"] == "House fund"
    assert client.get("/api/overview/history?scope=sample").json()["history"]
