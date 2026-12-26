import asyncio
from datetime import UTC, date, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect, select, text, update

from alembic import command
from portfolio_mcp import database as database_module
from portfolio_mcp.alpaca_connections import (
    PaperConnectionResolver,
    credential_binding,
)
from portfolio_mcp.alpaca_paper_link import validate_paper_credentials
from portfolio_mcp.alpaca_portfolio import AlpacaPortfolioProvider
from portfolio_mcp.api.app import create_app
from portfolio_mcp.auth import require_user
from portfolio_mcp.config import AlpacaMarketDataSettings
from portfolio_mcp.connection_store import (
    RELINK_REQUIRED,
    ConnectionStore,
    CredentialConflictError,
)
from portfolio_mcp.credential_crypto import (
    CredentialCipher,
    EncryptedCredential,
    PaperCredentials,
)
from portfolio_mcp.database import Database, _alembic_config
from portfolio_mcp.fixtures import FixturePortfolioProvider
from portfolio_mcp.provider import ProviderError, ProviderUnavailableError
from portfolio_mcp.provider_registry import ProviderRegistry
from portfolio_mcp.schema import (
    ConnectionCredentialRecord,
    DeskDispatchCursorRecord,
    DeskPreferenceRecord,
    PilotScheduleRecord,
    UserRecord,
)
from portfolio_mcp.users import UserStore

KEY_A = bytes(range(32))
KEY_B = bytes(range(32, 64))
A_KEY, A_SECRET = "PKSENTINELAPIKEYAAAA", "SECRETSENTINELAAAAAAAAAAAAAAAAAAAAAAAAAA"
A2_KEY, A2_SECRET = "PKSENTINELAPIKEYAAA2", "SECRETSENTINELAAAAAAAAAAAAAAAAAAAAAAAAA2"
B_KEY, B_SECRET = "PKSENTINELAPIKEYBBBB", "SECRETSENTINELBBBBBBBBBBBBBBBBBBBBBBBBBB"
LIVE_KEY, LIVE_SECRET = (
    "AKSENTINELLIVEKEY000",
    "SECRETSENTINELLIVE00000000000000000000000",
)
SECRETS = (A_KEY, A_SECRET, A2_KEY, A2_SECRET, B_KEY, B_SECRET, LIVE_SECRET)
UPSTREAM_A = "aaaaaaaa-0000-4000-8000-000000000001"
UPSTREAM_B = "bbbbbbbb-0000-4000-8000-000000000002"


class FakeBroker:
    """A fake Alpaca paper API keyed by API key ID."""

    def __init__(self) -> None:
        self.accounts = {
            A_KEY: (A_SECRET, UPSTREAM_A, "100.00"),
            A2_KEY: (A2_SECRET, UPSTREAM_A, "100.00"),
            B_KEY: (B_SECRET, UPSTREAM_B, "200.00"),
        }
        self.status: int | None = None
        self.urls: list[str] = []
        self.keys: list[str] = []

    def request(self, url: str, headers: dict[str, str]) -> tuple[int, object]:
        self.urls.append(url)
        self.keys.append(headers["APCA-API-KEY-ID"])
        assert url.startswith("https://paper-api.alpaca.markets/v2/")
        if self.status is not None:
            return self.status, {"message": "nope"}
        account = self.accounts.get(headers["APCA-API-KEY-ID"])
        if account is None or account[0] != headers["APCA-API-SECRET-KEY"]:
            return 401, {"message": "unauthorized"}
        _, upstream, cash = account
        if url.endswith("/v2/account"):
            return 200, {
                "id": upstream,
                "status": "ACTIVE",
                "trading_blocked": False,
                "account_blocked": False,
                "currency": "USD",
                "cash": cash,
            }
        if url.endswith("/v2/positions"):
            return 200, []
        return 404, {}


def _cipher(*versions: int) -> CredentialCipher:
    keys = {1: KEY_A, 2: KEY_B}
    return CredentialCipher({v: keys[v] for v in versions}, versions[0])


class Desk:
    def __init__(self, tmp_path, cipher: CredentialCipher | None = None, **extra):
        self.path = tmp_path / "portfolio.sqlite"
        self.url = f"sqlite:///{self.path}"
        self.broker = FakeBroker()
        broker = self.broker

        async def validate(credentials: PaperCredentials):
            return await validate_paper_credentials(credentials, broker)

        def factory(credentials: PaperCredentials) -> AlpacaPortfolioProvider:
            return AlpacaPortfolioProvider(
                AlpacaMarketDataSettings(credentials.api_key, credentials.secret_key),
                http_client=broker,
            )

        self.app = create_app(
            FixturePortfolioProvider(),
            database_url=self.url,
            fixture_identity=True,
            credential_cipher=cipher or _cipher(1),
            paper_validator=validate,
            paper_provider_factory=factory,
            **extra,
        )
        self.client = TestClient(self.app)
        self.database = Database(self.url)
        users = UserStore(self.database)
        self.user_a = users.provision_fixture_user()
        self.user_b = users.provision_fixture_user("user-b", legacy_owner=False)

    def as_user(self, user_id: str) -> TestClient:
        self.app.dependency_overrides[require_user] = lambda: user_id
        return self.client

    def link(self, user_id: str, key: str, secret: str):
        return self.as_user(user_id).post(
            "/api/connections/alpaca/paper",
            json={"api_key": key, "secret_key": secret},
        )

    def store(self, user_id: str) -> ConnectionStore:
        return ConnectionStore(self.database.for_user(user_id))

    def stored_bytes(self) -> bytes:
        if self.path.exists():
            return self.path.read_bytes()
        engine = create_engine(database_module.resolve_database_url(self.url))
        try:
            with engine.connect() as connection:
                return repr(
                    [
                        connection.execute(text(f"SELECT * FROM {table}")).all()
                        for table in inspect(connection).get_table_names()
                    ]
                ).encode()
        finally:
            engine.dispose()

    def assert_no_secrets(self, *texts: str) -> None:
        raw = self.stored_bytes()
        for secret in SECRETS:
            assert secret.encode() not in raw
            for value in texts:
                assert secret not in value


def test_links_encrypted_paper_account_for_one_user_only(tmp_path) -> None:
    desk = Desk(tmp_path)
    response = desk.link(desk.user_a, A_KEY, A_SECRET)
    assert response.status_code == 201
    linked = response.json()["connection"]
    assert linked["environment"] == "paper"
    assert linked["provider_route"] == "alpaca"
    assert linked["trade_enabled"] is False and linked["active"] is True
    assert UPSTREAM_A not in linked["account_id"]
    assert UPSTREAM_A not in linked["connection_id"]

    refreshed = desk.as_user(desk.user_a).post("/api/refresh")
    assert refreshed.status_code == 200, refreshed.text
    listing = desk.as_user(desk.user_a).get("/api/connections").json()
    assert [a["account_id"] for a in listing["accounts"]] == [linked["account_id"]]
    assert listing["configured"]["alpaca_paper"] is True

    other = desk.as_user(desk.user_b).get("/api/connections").json()
    assert other["accounts"] == []
    assert desk.link(desk.user_b, A2_KEY, A2_SECRET).status_code == 409
    assert desk.as_user(desk.user_b).get("/api/connections").json()["accounts"] == []
    assert desk.link(desk.user_b, B_KEY, B_SECRET).status_code == 201
    b_accounts = desk.as_user(desk.user_b).get("/api/connections").json()["accounts"]
    assert [a["account_id"] for a in b_accounts] != [linked["account_id"]]
    assert len(b_accounts) == 1
    foreign = desk.as_user(desk.user_b).put(
        f"/api/connections/{linked['connection_id']}/credentials",
        json={"api_key": B_KEY, "secret_key": B_SECRET, "version": 1},
    )
    assert foreign.status_code == 404
    assert (
        desk.as_user(desk.user_b)
        .post(f"/api/connections/{linked['connection_id']}/disconnect")
        .status_code
        == 404
    )
    desk.assert_no_secrets(response.text, refreshed.text, str(listing), foreign.text)


@pytest.mark.parametrize(
    ("status", "key", "secret", "expected"),
    [
        (None, LIVE_KEY, LIVE_SECRET, 422),
        (None, A_KEY, B_SECRET, 422),
        (403, A_KEY, A_SECRET, 422),
        (429, A_KEY, A_SECRET, 429),
        (500, A_KEY, A_SECRET, 503),
    ],
)
def test_failed_validation_never_creates_a_connection(
    tmp_path, status, key, secret, expected
) -> None:
    desk = Desk(tmp_path)
    desk.broker.status = status
    response = desk.link(desk.user_a, key, secret)
    assert response.status_code == expected
    assert desk.store(desk.user_a).account_routes() == []
    desk.assert_no_secrets(response.text)


def test_malformed_requests_do_not_echo_keys(tmp_path) -> None:
    desk = Desk(tmp_path)
    response = desk.as_user(desk.user_a).post(
        "/api/connections/alpaca/paper",
        json={"api_key": A_KEY, "secret_key": A_SECRET, "extra": A_SECRET},
    )
    assert response.status_code == 422
    desk.assert_no_secrets(response.text)
    assert desk.store(desk.user_a).account_routes() == []


def test_server_environment_alpaca_fallback_is_disabled(tmp_path) -> None:
    server_keys = AlpacaPortfolioProvider(
        AlpacaMarketDataSettings(A_KEY, A_SECRET), http_client=FakeBroker()
    )
    desk = Desk(tmp_path, configured_providers={"alpaca": server_keys})
    response = desk.as_user(desk.user_a).post("/api/connections/alpaca")
    assert response.status_code == 503
    assert desk.store(desk.user_a).account_routes() == []
    assert (
        "alpaca"
        not in desk.as_user(desk.user_a).get("/api/connections").json()["configured"]
    )


def test_replace_keys_checks_upstream_version_and_disables_trading(tmp_path) -> None:
    desk = Desk(tmp_path)
    linked = desk.link(desk.user_a, A_KEY, A_SECRET).json()["connection"]
    store = desk.store(desk.user_a)
    with desk.database.for_user(desk.user_a).sessions.begin() as session:
        session.execute(text("UPDATE account_routes SET trade_enabled = true"))
    path = f"/api/connections/{linked['connection_id']}/credentials"
    client = desk.as_user(desk.user_a)
    wrong = client.put(
        path, json={"api_key": B_KEY, "secret_key": B_SECRET, "version": 1}
    )
    assert wrong.status_code == 409
    stale = client.put(
        path, json={"api_key": A2_KEY, "secret_key": A2_SECRET, "version": 0}
    )
    assert stale.status_code == 409
    replaced = client.put(
        path, json={"api_key": A2_KEY, "secret_key": A2_SECRET, "version": 1}
    )
    assert replaced.status_code == 200, replaced.text
    body = replaced.json()["connection"]
    assert body["credential_version"] == 2
    assert body["trade_enabled"] is False
    assert body["account_id"] == linked["account_id"]
    route = store.account_route(linked["account_id"])
    assert route is not None and route.version == linked["version"] + 1
    desk.broker.accounts.pop(A_KEY)
    assert client.post("/api/refresh").status_code == 200
    desk.assert_no_secrets(wrong.text, stale.text, replaced.text)


def test_disconnect_deletes_keys_and_relink_restores_history(tmp_path) -> None:
    desk = Desk(tmp_path)
    linked = desk.link(desk.user_a, A_KEY, A_SECRET).json()["connection"]
    client = desk.as_user(desk.user_a)
    path = f"/api/connections/{linked['connection_id']}/disconnect"
    assert client.post(path).status_code == 200
    assert client.post(path).status_code == 200
    with desk.database.for_user(desk.user_a).sessions() as session:
        assert session.get(ConnectionCredentialRecord, linked["connection_id"]) is None
    route = desk.store(desk.user_a).account_route(linked["account_id"])
    assert route is not None and not route.active and not route.trade_enabled
    assert desk.link(desk.user_b, A2_KEY, A2_SECRET).status_code == 409
    relinked = desk.link(desk.user_a, A2_KEY, A2_SECRET)
    assert relinked.status_code == 201, relinked.text
    restored = relinked.json()["connection"]
    assert restored["account_id"] == linked["account_id"]
    assert restored["connection_id"] == linked["connection_id"]
    assert restored["trade_enabled"] is False
    assert desk.link(desk.user_a, A_KEY, A_SECRET).status_code == 409


def test_legacy_link_is_restored_only_on_exact_upstream_match(tmp_path) -> None:
    desk = Desk(tmp_path)
    store = desk.store(desk.user_a)
    store.save_connection("alpaca", "alpaca", "paper", RELINK_REQUIRED, False)
    store.save_account_route("alpaca:legacy", "alpaca", UPSTREAM_B)
    listing = desk.as_user(desk.user_a).get("/api/connections").json()["accounts"]
    assert listing[0]["relink_required"] is True
    other = desk.link(desk.user_a, A_KEY, A_SECRET).json()["connection"]
    assert other["account_id"] != "alpaca:legacy"
    restored = desk.link(desk.user_a, B_KEY, B_SECRET).json()["connection"]
    assert restored["account_id"] == "alpaca:legacy"
    assert restored["connection_id"] == "alpaca"
    assert restored["relink_required"] is False
    assert restored["trade_enabled"] is False


def _resolver(desk: Desk, cipher: CredentialCipher, user_id: str):
    store = desk.store(user_id)

    def factory(credentials: PaperCredentials) -> AlpacaPortfolioProvider:
        return AlpacaPortfolioProvider(
            AlpacaMarketDataSettings(credentials.api_key, credentials.secret_key),
            http_client=desk.broker,
        )

    return store, PaperConnectionResolver(store, user_id, cipher, factory)


def test_corrupt_or_swapped_ciphertext_fails_closed(tmp_path) -> None:
    desk = Desk(tmp_path)
    a = desk.link(desk.user_a, A_KEY, A_SECRET).json()["connection"]
    b = desk.link(desk.user_b, B_KEY, B_SECRET).json()["connection"]
    store, resolver = _resolver(desk, _cipher(1), desk.user_a)
    route = store.account_route(a["account_id"])
    assert route is not None
    assert resolver.provider(route) is resolver.provider(route)

    engine = create_engine(database_module.resolve_database_url(desk.url))
    with engine.begin() as connection:
        b_cipher = connection.execute(
            text(
                "SELECT ciphertext, nonce FROM connection_credentials "
                "WHERE user_id = :u"
            ),
            {"u": desk.user_b},
        ).one()
        connection.execute(
            text(
                "UPDATE connection_credentials SET ciphertext = :c, nonce = :n "
                "WHERE connection_id = :id"
            ),
            {"c": b_cipher[0], "n": b_cipher[1], "id": a["connection_id"]},
        )
    _, fresh = _resolver(desk, _cipher(1), desk.user_a)
    with pytest.raises(ProviderUnavailableError) as error:
        fresh.provider(route)
    assert B_SECRET not in str(error.value)
    with engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE connection_credentials SET ciphertext = :c "
                "WHERE connection_id = :id"
            ),
            {"c": b"corrupt", "id": a["connection_id"]},
        )
    with pytest.raises(ProviderUnavailableError):
        _resolver(desk, _cipher(1), desk.user_a)[1].provider(route)
    b_store, b_resolver = _resolver(desk, _cipher(1), desk.user_b)
    b_route = b_store.account_route(b["account_id"])
    assert b_route is not None and b_resolver.provider(b_route)
    engine.dispose()


def test_key_rotation_reencrypts_and_retired_key_fails(tmp_path) -> None:
    desk = Desk(tmp_path)
    a = desk.link(desk.user_a, A_KEY, A_SECRET).json()["connection"]
    store, rotating = _resolver(desk, _cipher(2, 1), desk.user_a)
    route = store.account_route(a["account_id"])
    assert route is not None
    with pytest.raises(ProviderUnavailableError):
        _resolver(desk, _cipher(2), desk.user_a)[1].provider(route)
    rotating.provider(route)
    stored = store.credential(a["connection_id"])
    assert stored is not None and stored.encrypted.key_version == 2
    assert _resolver(desk, _cipher(2), desk.user_a)[1].provider(route)
    with pytest.raises(ProviderUnavailableError):
        _resolver(desk, _cipher(1), desk.user_a)[1].provider(route)


def test_stale_route_cannot_use_revoked_or_replaced_keys(tmp_path) -> None:
    desk = Desk(tmp_path)
    a = desk.link(desk.user_a, A_KEY, A_SECRET).json()["connection"]
    store, resolver = _resolver(desk, _cipher(1), desk.user_a)
    route = store.account_route(a["account_id"])
    assert route is not None
    resolver.require_current(route)
    client = desk.as_user(desk.user_a)
    client.put(
        f"/api/connections/{a['connection_id']}/credentials",
        json={"api_key": A2_KEY, "secret_key": A2_SECRET, "version": 1},
    )
    with pytest.raises(ProviderUnavailableError):
        resolver.require_current(route)
    with pytest.raises(ProviderUnavailableError):
        _resolver(desk, _cipher(1), desk.user_a)[1].provider(route)
    current = store.account_route(a["account_id"])
    assert current is not None
    client.post(f"/api/connections/{a['connection_id']}/disconnect")
    with pytest.raises(ProviderUnavailableError):
        resolver.require_current(current)
    with pytest.raises(ProviderUnavailableError):
        _resolver(desk, _cipher(1), desk.user_a)[1].provider(current)


def test_ciphertext_is_bound_to_owner_and_connection(tmp_path) -> None:
    cipher = _cipher(1)
    credentials = PaperCredentials(A_KEY, A_SECRET)
    sealed = cipher.encrypt(credential_binding("u1", "c1", UPSTREAM_A), credentials)
    assert cipher.decrypt(credential_binding("u1", "c1", UPSTREAM_A), sealed)
    for binding in (
        credential_binding("u2", "c1", UPSTREAM_A),
        credential_binding("u1", "c2", UPSTREAM_A),
        credential_binding("u1", "c1", UPSTREAM_B),
    ):
        with pytest.raises(ValueError):
            cipher.decrypt(binding, sealed)


def test_migration_requires_legacy_alpaca_relink(tmp_path) -> None:
    resolved = database_module.resolve_database_url(
        f"sqlite:///{tmp_path / 'legacy.sqlite'}"
    )
    config = _alembic_config(resolved)
    command.upgrade(config, "20261214_0031")
    now = datetime(2026, 12, 14, tzinfo=UTC).isoformat()
    engine = create_engine(resolved)
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO users (id, issuer, subject, enabled, is_legacy_owner, "
                "created_at) VALUES ('u1', 'https://clerk', 'larry', true, true, :now)"
            ),
            {"now": now},
        )
        connection.execute(
            text(
                "INSERT INTO connections (id, provider_route, environment, "
                "credential_reference, active, user_id) VALUES "
                "('alpaca', 'alpaca', 'paper', 'server_env:alpaca', true, 'u1'), "
                "('fixture', 'fixture', 'fixture', 'fixture', true, 'u1')"
            )
        )
        connection.execute(
            text(
                "INSERT INTO account_routes (account_id, connection_id, "
                "upstream_account_id, included, trade_enabled, version, user_id) "
                "VALUES ('alpaca:x', 'alpaca', 'x', true, true, 3, 'u1'), "
                "('f', 'fixture', 'f', true, true, 0, 'u1')"
            )
        )
    command.upgrade(config, "head")
    with engine.connect() as connection:
        assert [
            (row[0], bool(row[1]), row[2])
            for row in connection.execute(
                text(
                    "SELECT id, active, credential_reference FROM connections "
                    "ORDER BY id"
                )
            )
        ] == [("alpaca", False, RELINK_REQUIRED), ("fixture", True, "fixture")]
        assert [
            (row[0], bool(row[1]), row[2])
            for row in connection.execute(
                text(
                    "SELECT account_id, trade_enabled, version FROM account_routes "
                    "ORDER BY account_id"
                )
            )
        ] == [("alpaca:x", False, 4), ("f", True, 0)]
    command.downgrade(config, "20261214_0031")
    with engine.connect() as connection:
        row = connection.execute(
            text(
                "SELECT active, credential_reference FROM connections "
                "WHERE id = 'alpaca'"
            )
        ).one()
        assert (bool(row[0]), row[1]) == (False, "server_env:alpaca")
    engine.dispose()
    command.upgrade(config, "head")


def _populate_desk_state(desk: Desk) -> None:
    now = datetime(2026, 12, 14, 15, tzinfo=UTC)
    with desk.database.unscoped_sessions.begin() as session:
        session.execute(
            update(UserRecord)
            .where(UserRecord.id == desk.user_b)
            .values(admitted_via="invited")
        )
        for user_id in (desk.user_a, desk.user_b):
            session.add(
                DeskPreferenceRecord(
                    user_id=user_id, automation_enabled=True, updated_at=now
                )
            )
        session.add(
            DeskDispatchCursorRecord(
                name="desk_tick",
                last_served_user_id=desk.user_b,
                bars_synced_on=date(2026, 12, 14),
                updated_at=now,
            )
        )
        session.add(
            PilotScheduleRecord(
                user_id=desk.user_a,
                strategy_id="momentum",
                strategy_revision=1,
                mandate_id="mandate-a",
                trading_date=date(2026, 12, 15),
                approved_at=now,
            )
        )


def _desk_state(desk: Desk) -> dict[str, object]:
    engine = create_engine(database_module.resolve_database_url(desk.url))
    try:
        with engine.connect() as connection:
            return {
                "revision": connection.execute(
                    text("SELECT version_num FROM alembic_version")
                ).scalar_one(),
                "admitted": connection.execute(
                    text("SELECT id, admitted_via FROM users ORDER BY id")
                ).all(),
                "preferences": connection.execute(
                    text(
                        "SELECT user_id, automation_enabled FROM desk_preferences "
                        "ORDER BY user_id"
                    )
                ).all(),
                "cursor": connection.execute(
                    text(
                        "SELECT name, last_served_user_id, bars_synced_on "
                        "FROM desk_dispatch_cursor"
                    )
                ).all(),
                "credentials": connection.execute(
                    text("SELECT count(*) FROM connection_credentials")
                ).scalar_one(),
                "pilots": connection.execute(
                    text(
                        "SELECT user_id, strategy_id, trading_date, attempted_at "
                        "FROM pilot_schedules"
                    )
                ).all(),
            }
    finally:
        engine.dispose()


@pytest.mark.parametrize("target", ["20261214_0031", "-4", "head-4", "base"])
def test_a_refused_downgrade_leaves_the_desk_intact(tmp_path, target) -> None:
    desk = Desk(tmp_path)
    a = desk.link(desk.user_a, A_KEY, A_SECRET).json()["connection"]
    _populate_desk_state(desk)
    before = _desk_state(desk)
    assert before["revision"] == "20261226_0035"
    assert before["credentials"] == 1
    config = _alembic_config(database_module.resolve_database_url(desk.url))

    with pytest.raises(RuntimeError, match="Disconnect linked paper accounts"):
        command.downgrade(config, target)

    assert _desk_state(desk) == before
    desk.as_user(desk.user_a).post(f"/api/connections/{a['connection_id']}/disconnect")
    command.downgrade(config, "20261214_0031")


@pytest.mark.parametrize("first", ["20261220_0034", "20261214_0033", "-2"])
def test_a_staged_downgrade_still_asks_before_dropping_anything(
    tmp_path, first
) -> None:
    desk = Desk(tmp_path)
    desk.link(desk.user_a, A_KEY, A_SECRET)
    _populate_desk_state(desk)
    config = _alembic_config(database_module.resolve_database_url(desk.url))
    command.downgrade(config, first)
    before = _desk_state(desk)

    with pytest.raises(RuntimeError, match="Disconnect linked paper accounts"):
        command.downgrade(config, "20261214_0031")

    assert _desk_state(desk) == before


@pytest.mark.parametrize("target", ["20261214_0032", "-3", "head-3"])
def test_downgrading_only_desk_preferences_keeps_stored_keys(tmp_path, target) -> None:
    desk = Desk(tmp_path)
    desk.link(desk.user_a, A_KEY, A_SECRET)
    config = _alembic_config(database_module.resolve_database_url(desk.url))
    command.downgrade(config, target)
    with desk.database.unscoped_sessions() as session:
        assert len(session.scalars(select(ConnectionCredentialRecord)).all()) == 1


def test_one_revoked_connection_does_not_hide_the_others(tmp_path) -> None:
    desk = Desk(tmp_path)
    a = desk.link(desk.user_a, A_KEY, A_SECRET).json()["connection"]
    b = desk.link(desk.user_a, B_KEY, B_SECRET).json()["connection"]
    desk.broker.accounts.pop(A_KEY)
    store, resolver = _resolver(desk, _cipher(1), desk.user_a)
    registry = ProviderRegistry(store, {}, resolver)
    accounts = asyncio.run(registry.list_accounts())
    assert {account.id for account in accounts} == {
        a["account_id"],
        b["account_id"],
    }
    asyncio.run(registry.get_holdings(b["account_id"]))
    with pytest.raises(ProviderError):
        asyncio.run(registry.get_holdings(a["account_id"]))
    with pytest.raises(ProviderError):
        asyncio.run(registry.get_account_capabilities([a["account_id"]]))
    refreshed = desk.as_user(desk.user_a).post("/api/refresh").json()["refresh"]
    assert refreshed["status"] == "partial"


def _enable_trading(desk: Desk, user_id: str) -> None:
    with desk.database.for_user(user_id).sessions.begin() as session:
        session.execute(text("UPDATE account_routes SET trade_enabled = true"))


def test_submission_holds_the_connection_until_the_broker_answers(tmp_path) -> None:
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    desk = Desk(tmp_path)
    a = desk.link(desk.user_a, A_KEY, A_SECRET).json()["connection"]
    desk.link(desk.user_b, B_KEY, B_SECRET)
    store = desk.store(desk.user_a)
    _enable_trading(desk, desk.user_a)
    route = store.account_route(a["account_id"])
    assert route is not None
    entered, release = Event(), Event()

    def dispatch():
        entered.set()
        assert release.wait(5)
        return 200, {"id": "order-1"}

    client = desk.as_user(desk.user_a)
    with ThreadPoolExecutor(max_workers=1) as pool:
        inflight = pool.submit(store.dispatch_submission, route, dispatch)
        assert entered.wait(5)
        replaced = client.put(
            f"/api/connections/{a['connection_id']}/credentials",
            json={"api_key": A2_KEY, "secret_key": A2_SECRET, "version": 1},
        )
        disconnected = client.post(f"/api/connections/{a['connection_id']}/disconnect")
        b_routes = desk.store(desk.user_b).account_routes()
        release.set()
        assert inflight.result() == (200, {"id": "order-1"})
    assert replaced.status_code == 409
    assert disconnected.status_code == 409
    assert b_routes and b_routes[0].active


def test_submission_with_replaced_keys_never_reaches_the_broker(tmp_path) -> None:
    from portfolio_mcp.execution import ExecutionPreflightError

    desk = Desk(tmp_path)
    a = desk.link(desk.user_a, A_KEY, A_SECRET).json()["connection"]
    store = desk.store(desk.user_a)
    _enable_trading(desk, desk.user_a)
    stale = store.account_route(a["account_id"])
    assert stale is not None
    replaced = desk.as_user(desk.user_a).put(
        f"/api/connections/{a['connection_id']}/credentials",
        json={"api_key": A2_KEY, "secret_key": A2_SECRET, "version": 1},
    )
    assert replaced.status_code == 200
    sent: list[str] = []
    with pytest.raises(ExecutionPreflightError):
        store.dispatch_submission(stale, lambda: (sent.append("POST"), (200, {}))[1])
    assert sent == []


def test_submission_transport_failure_stays_an_unknown_outcome(tmp_path) -> None:
    from portfolio_mcp.execution import ExecutionPreflightError

    desk = Desk(tmp_path)
    a = desk.link(desk.user_a, A_KEY, A_SECRET).json()["connection"]
    store = desk.store(desk.user_a)
    _enable_trading(desk, desk.user_a)
    route = store.account_route(a["account_id"])
    assert route is not None

    def timeout():
        raise TimeoutError("broker timed out")

    with pytest.raises(Exception) as raised:
        store.dispatch_submission(route, timeout)
    assert not isinstance(raised.value, ExecutionPreflightError)


def _legacy_database(tmp_path, *connections):
    url = f"sqlite:///{tmp_path / 'legacy-reserve.sqlite'}"
    resolved = database_module.resolve_database_url(url)
    command.upgrade(_alembic_config(resolved), "20261214_0031")
    engine = create_engine(resolved)
    now = datetime(2026, 12, 14, tzinfo=UTC).isoformat()
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO users (id, issuer, subject, enabled, is_legacy_owner, "
                "created_at) VALUES "
                "('u1', 'https://clerk', 'larry', true, true, :now), "
                "('u2', 'https://clerk', 'other', true, false, :now)"
            ),
            {"now": now},
        )
        for connection_id in dict.fromkeys(link[0] for link in connections):
            connection.execute(
                text(
                    "INSERT INTO connections (id, provider_route, environment, "
                    "credential_reference, active, user_id) VALUES (:id, 'alpaca', "
                    "'paper', 'server_env:alpaca', true, 'u1')"
                ),
                {"id": connection_id},
            )
        for connection_id, account_id, upstream in connections:
            connection.execute(
                text(
                    "INSERT INTO account_routes (account_id, connection_id, "
                    "upstream_account_id, included, trade_enabled, version, user_id) "
                    "VALUES (:account, :id, :upstream, true, true, 0, 'u1')"
                ),
                {"account": account_id, "id": connection_id, "upstream": upstream},
            )
    engine.dispose()
    return url, resolved


def _fake_encrypt(_: str) -> EncryptedCredential:
    return EncryptedCredential(1, b"\0" * 12, b"ciphertext")


def test_migration_reserves_legacy_paper_bindings(tmp_path) -> None:
    url, resolved = _legacy_database(tmp_path, ("alpaca", "alpaca:x", UPSTREAM_A))
    command.upgrade(_alembic_config(resolved), "head")
    engine = create_engine(resolved)
    with engine.connect() as connection:
        assert connection.execute(
            text("SELECT upstream_binding, active FROM connections")
        ).one() == (f"alpaca:paper:{UPSTREAM_A}", False)
    engine.dispose()
    database = Database(url)
    with pytest.raises(CredentialConflictError, match="cannot be linked"):
        ConnectionStore(database.for_user("u2")).link_paper_account(
            UPSTREAM_A, _fake_encrypt
        )
    restored = ConnectionStore(database.for_user("u1")).link_paper_account(
        UPSTREAM_A, _fake_encrypt
    )
    assert restored.account_id == "alpaca:x"
    assert restored.active and not restored.trade_enabled


@pytest.mark.parametrize(
    "links",
    [
        [("one", "alpaca:1", UPSTREAM_A), ("two", "alpaca:2", UPSTREAM_A)],
        [("one", "alpaca:1", UPSTREAM_A), ("one", "alpaca:2", UPSTREAM_B)],
    ],
)
def test_migration_refuses_ambiguous_legacy_links(tmp_path, links) -> None:
    _, resolved = _legacy_database(tmp_path, *links)
    with pytest.raises(RuntimeError, match="ambiguous"):
        command.upgrade(_alembic_config(resolved), "head")
    engine = create_engine(resolved)
    with engine.begin() as connection:
        connection.execute(
            text("DELETE FROM account_routes WHERE account_id = 'alpaca:2'")
        )
    engine.dispose()
    command.upgrade(_alembic_config(resolved), "head")


def test_concurrent_links_of_one_upstream_admit_one_owner(tmp_path) -> None:
    from concurrent.futures import ThreadPoolExecutor

    desk = Desk(tmp_path)
    stores = [desk.store(desk.user_a), desk.store(desk.user_b)]

    def link(store: ConnectionStore) -> str:
        try:
            store.link_paper_account(UPSTREAM_A, _fake_encrypt)
        except CredentialConflictError as error:
            return str(error)
        return "linked"

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = sorted(pool.map(link, stores))
    assert results == ["This Alpaca paper account cannot be linked", "linked"]


def test_failed_key_replacement_keeps_the_old_link(tmp_path) -> None:
    desk = Desk(tmp_path)
    a = desk.link(desk.user_a, A_KEY, A_SECRET).json()["connection"]
    store = desk.store(desk.user_a)
    before = store.credential(a["connection_id"])
    path = f"/api/connections/{a['connection_id']}/credentials"
    rejected = desk.as_user(desk.user_a).put(
        path, json={"api_key": A2_KEY, "secret_key": "WRONGSECRET000", "version": 1}
    )
    assert rejected.status_code == 422
    desk.broker.status = 503
    outage = desk.as_user(desk.user_a).put(
        path, json={"api_key": A2_KEY, "secret_key": A2_SECRET, "version": 1}
    )
    assert outage.status_code == 503
    desk.broker.status = None
    assert store.credential(a["connection_id"]) == before
    store_view, resolver = _resolver(desk, _cipher(1), desk.user_a)
    registry = ProviderRegistry(store_view, {}, resolver)
    asyncio.run(registry.get_holdings(a["account_id"]))
    assert desk.broker.keys[-1] == A_KEY


def test_each_connection_uses_its_own_keys(tmp_path) -> None:
    desk = Desk(tmp_path)
    a = desk.link(desk.user_a, A_KEY, A_SECRET).json()["connection"]
    b = desk.link(desk.user_a, B_KEY, B_SECRET).json()["connection"]
    store, resolver = _resolver(desk, _cipher(1), desk.user_a)
    registry = ProviderRegistry(store, {}, resolver)
    for account, key in ((a, A_KEY), (b, B_KEY), (a, A_KEY)):
        asyncio.run(registry.get_holdings(account["account_id"]))
        assert desk.broker.keys[-1] == key
    other_store, other = _resolver(desk, _cipher(1), desk.user_b)
    with pytest.raises(ProviderError):
        asyncio.run(
            ProviderRegistry(other_store, {}, other).get_holdings(a["account_id"])
        )


def test_server_alpaca_keys_never_become_an_account_source() -> None:
    from portfolio_mcp import bootstrap

    environment = {
        "ALPACA_PAPER_API_KEY": "synthetic-paper-key",
        "ALPACA_PAPER_SECRET_KEY": "synthetic-paper-secret",
    }
    assert "alpaca" not in bootstrap.create_dashboard_providers(environment)
    assert (
        bootstrap.create_dashboard_providers(
            {**environment, "PORTFOLIO_PROVIDER": "alpaca"}
        )
        == {}
    )


def test_calendar_uses_market_data_only_and_fails_closed() -> None:
    from portfolio_mcp.alpaca_market_data import AlpacaMarketDataProvider
    from portfolio_mcp.api.app import default_market_calendar
    from portfolio_mcp.fixtures import FixtureMarketDataProvider
    from portfolio_mcp.market_calendar import (
        AlpacaMarketCalendar,
        WeekdayMarketCalendar,
    )
    from portfolio_mcp.provider_registry import UnavailableMarketDataProvider

    broker = FakeBroker()
    data = AlpacaMarketDataProvider(
        AlpacaMarketDataSettings("market-data-key", "market-data-secret"),
        http_client=broker,
    )
    calendar = default_market_calendar(data)
    assert isinstance(calendar, AlpacaMarketCalendar)
    assert not hasattr(data, "list_accounts")
    assert isinstance(
        default_market_calendar(FixtureMarketDataProvider()), WeekdayMarketCalendar
    )
    with pytest.raises(ProviderUnavailableError):
        asyncio.run(
            default_market_calendar(UnavailableMarketDataProvider()).sessions(
                date(2026, 12, 14), date(2026, 12, 15)
            )
        )


def test_schwab_quotes_keep_a_market_data_only_calendar() -> None:
    from portfolio_mcp.bootstrap import create_market_calendar
    from portfolio_mcp.market_calendar import AlpacaMarketCalendar
    from portfolio_mcp.provider_registry import UnavailableMarketDataProvider

    quotes = UnavailableMarketDataProvider()
    environment = {
        "ALPACA_PAPER_API_KEY": "market-data-key",
        "ALPACA_PAPER_SECRET_KEY": "market-data-secret",
    }
    assert isinstance(create_market_calendar(quotes, environment), AlpacaMarketCalendar)
    assert create_market_calendar(quotes, {}) is None


def test_revoked_key_keeps_its_capability_history_and_spares_the_others(
    tmp_path,
) -> None:
    from portfolio_mcp.schema import AccountCapabilityRecord

    desk = Desk(tmp_path)
    a = desk.link(desk.user_a, A_KEY, A_SECRET).json()["connection"]["account_id"]
    b = desk.link(desk.user_a, B_KEY, B_SECRET).json()["connection"]["account_id"]
    client = desk.as_user(desk.user_a)

    def stored() -> dict[str, tuple[object, bool]]:
        with desk.database.for_user(desk.user_a).sessions() as session:
            return {
                record.account_id: (record.last_success_at, record.is_stale)
                for record in session.scalars(select(AccountCapabilityRecord))
            }

    assert client.post("/api/refresh").json()["refresh"]["status"] == "success"
    before = stored()
    assert before[a][1] is False and before[b][1] is False
    desk.broker.accounts.pop(A_KEY)
    assert client.post("/api/refresh").json()["refresh"]["status"] == "partial"
    after = stored()
    assert after[a] == (before[a][0], True)
    assert after[b][1] is False
