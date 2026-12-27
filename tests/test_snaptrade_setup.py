import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from portfolio_mcp.api.app import create_app
from portfolio_mcp.auth import require_user
from portfolio_mcp.config import SnapTradeSettings, snaptrade_api_stub
from portfolio_mcp.credential_crypto import CredentialCipher
from portfolio_mcp.fixtures import FixturePortfolioProvider
from portfolio_mcp.provider import (
    ProviderAuthenticationError,
    ProviderConfigurationError,
    ProviderUnavailableError,
)
from portfolio_mcp.schema import ProviderAppCredentialRecord
from portfolio_mcp.snaptrade import SnapTradeProvider
from portfolio_mcp.snaptrade_setup import save_settings, stored_revision
from tests.tenant_support import owner_database, user_database

CLIENT_ID, CONSUMER_KEY = "SENTINEL-CLIENT-ID", "SENTINEL-CONSUMER-KEY-0000000000"
KEYS = {"client_id": CLIENT_ID, "consumer_key": CONSUMER_KEY}
SETUP = "/api/connections/snaptrade/setup"
KEYS_SETTINGS = SnapTradeSettings(client_id=CLIENT_ID, consumer_key=CONSUMER_KEY)


class FakeSnapTrade(SnapTradeProvider):
    def __init__(self, settings: SnapTradeSettings, outage: bool = False) -> None:
        self.settings = settings
        self.outage = outage
        self.portal_kwargs: list[dict] = []
        self.fixture = FixturePortfolioProvider()

    async def connection_accounts(self):
        if self.outage:
            raise ProviderUnavailableError("SnapTrade is temporarily unavailable")
        if self.settings.consumer_key != CONSUMER_KEY:
            raise ProviderAuthenticationError("Unable to authenticate with SnapTrade")
        return [("fictional-auth", True, ["schwab-taxable-demo"])]

    async def connection_portal_url(self, *, broker=None, reconnect=None):
        return f"https://app.snaptrade.com/fictional?broker={broker}"

    async def list_accounts(self):
        return [
            account
            for account in await self.fixture.list_accounts()
            if account.id == "schwab-taxable-demo"
        ]


class Desk:
    def __init__(self, tmp_path, cipher: CredentialCipher | None = None, **extra):
        self.url = f"sqlite:///{tmp_path / 'portfolio.db'}"
        self.owner = owner_database(self.url).user_id
        self.other = user_database(self.url, "another-user").user_id
        self.built: list[FakeSnapTrade] = []
        self.outage = False
        self.cipher = cipher
        self.extra = extra

    def app(self):
        def factory(settings: SnapTradeSettings) -> FakeSnapTrade:
            self.built.append(FakeSnapTrade(settings, self.outage))
            return self.built[-1]

        return create_app(
            FixturePortfolioProvider(),
            configured_providers={},
            database_url=self.url,
            credential_cipher=self.cipher,
            snaptrade_factory=factory,
            **self.extra,
        )

    def client(self, user_id: str, app=None) -> TestClient:
        app = app or self.app()
        app.dependency_overrides[require_user] = lambda: user_id
        return TestClient(app)


def _cipher() -> CredentialCipher:
    return CredentialCipher({1: bytes(range(32))}, 1)


def _ready(client: TestClient) -> dict[str, bool]:
    listing = client.get("/api/connections").json()
    return {
        option["id"]: option["available"]
        for option in listing["options"]
        if option["id"] in ("schwab", "fidelity")
    }


def test_owner_saves_keys_and_brokerages_are_ready_without_restart(
    tmp_path, monkeypatch
):
    monkeypatch.delenv("CREDENTIAL_ENCRYPTION_KEY", raising=False)
    desk = Desk(tmp_path, _cipher())
    app = desk.app()
    client = desk.client(desk.owner, app)

    before = client.get("/api/connections").json()
    assert before["snaptrade_setup"] == {"can_edit": True, "saved": False}
    assert _ready(client) == {"schwab": False, "fidelity": False}
    steps = " ".join(before["options"][1]["next_steps"])
    assert "no restart" in steps and "SNAPTRADE_CLIENT_ID" not in steps
    assert client.post("/api/connections/snaptrade/portal").status_code == 503

    saved = client.put(SETUP, json=KEYS)
    assert saved.status_code == 200
    assert saved.json() == {"configured": True, "saved": True}
    assert CONSUMER_KEY not in saved.text and CLIENT_ID not in saved.text

    after = client.get("/api/connections")
    assert after.json()["snaptrade_setup"] == {"can_edit": True, "saved": True}
    assert CONSUMER_KEY not in after.text and CLIENT_ID not in after.text
    assert _ready(client) == {"schwab": True, "fidelity": True}
    portal = client.post("/api/connections/snaptrade/portal?broker=SCHWAB")
    assert portal.status_code == 200

    # Linked accounts stay read-only: trading cannot be switched on.
    assert client.post("/api/connections/snaptrade").status_code == 200
    account = client.get("/api/connections").json()["accounts"][0]
    assert account["access"] == "read_only" and account["trade_enabled"] is False
    assert (
        client.put(
            f"/api/accounts/{account['account_id']}/connection-settings",
            json={"version": account["version"], "trade_enabled": True},
        ).status_code
        == 422
    )


def test_saved_keys_are_encrypted_and_load_in_another_process(tmp_path):
    desk = Desk(tmp_path, _cipher())
    first = desk.client(desk.owner)
    second = desk.client(desk.owner)
    assert _ready(second) == {"schwab": False, "fidelity": False}

    assert first.put(SETUP, json=KEYS).status_code == 200

    with owner_database(desk.url).sessions() as session:
        rows = session.scalars(select(ProviderAppCredentialRecord)).all()
        stored = [(row.user_id, row.revision, row.ciphertext) for row in rows]
    assert [row[:2] for row in stored] == [(desk.owner, 1)]
    assert CONSUMER_KEY.encode() not in stored[0][2]
    assert CLIENT_ID.encode() not in stored[0][2]

    # A second already-running instance picks the keys up on its next request.
    assert _ready(second) == {"schwab": True, "fidelity": True}
    assert desk.built[-1].settings.consumer_key == CONSUMER_KEY
    assert CONSUMER_KEY not in repr(desk.built[-1].settings)
    # A fresh instance loads them at startup with no server variables.
    assert _ready(desk.client(desk.owner)) == {"schwab": True, "fidelity": True}


def test_only_the_owner_can_save_and_only_the_owner_gets_snaptrade(tmp_path):
    desk = Desk(tmp_path, _cipher())
    app = desk.app()
    other = desk.client(desk.other, app)
    refused = other.put(SETUP, json=KEYS)
    assert refused.status_code == 403
    assert desk.built == []
    assert other.get("/api/connections").json()["snaptrade_setup"] == {
        "can_edit": False,
        "saved": False,
    }

    assert desk.client(desk.owner, app).put(SETUP, json=KEYS).status_code == 200
    other = desk.client(desk.other, app)
    assert _ready(other) == {"schwab": False, "fidelity": False}
    assert other.post("/api/connections/snaptrade/portal").status_code == 503


def test_rejected_or_unverified_keys_are_not_saved(tmp_path):
    desk = Desk(tmp_path, _cipher())
    client = desk.client(desk.owner)

    wrong = client.put(SETUP, json={**KEYS, "consumer_key": "WRONG-SENTINEL"})
    assert wrong.status_code == 422
    assert "WRONG-SENTINEL" not in wrong.text
    malformed = client.put(SETUP, json={"client_id": "", "consumer_key": "X-SENTINEL"})
    assert malformed.status_code == 422
    assert "X-SENTINEL" not in malformed.text
    desk.outage = True
    assert client.put(SETUP, json=KEYS).status_code == 503
    desk.outage = False

    assert client.get("/api/connections").json()["snaptrade_setup"]["saved"] is False
    assert _ready(client) == {"schwab": False, "fidelity": False}

    # Replacing working keys with bad ones keeps the working ones.
    assert client.put(SETUP, json=KEYS).status_code == 200
    assert client.put(SETUP, json={**KEYS, "consumer_key": "WRONG"}).status_code == 422
    assert _ready(client) == {"schwab": True, "fidelity": True}


def test_setup_needs_encrypted_storage(tmp_path, monkeypatch):
    monkeypatch.delenv("CREDENTIAL_ENCRYPTION_KEY", raising=False)
    desk = Desk(tmp_path)
    client = desk.client(desk.owner)
    assert client.put(SETUP, json=KEYS).status_code == 503
    assert client.get("/api/connections").json()["snaptrade_setup"] == {
        "can_edit": False,
        "saved": False,
    }


def test_keys_saved_under_a_missing_encryption_key_fail_closed(tmp_path):
    desk = Desk(tmp_path, _cipher())
    assert desk.client(desk.owner).put(SETUP, json=KEYS).status_code == 200

    desk.cipher = CredentialCipher({2: bytes(range(32, 64))}, 2)
    client = desk.client(desk.owner)
    assert _ready(client) == {"schwab": False, "fidelity": False}
    assert client.post("/api/connections/snaptrade/portal").status_code == 503


def test_saved_keys_move_to_the_current_encryption_key(tmp_path):
    desk = Desk(tmp_path, _cipher())
    assert desk.client(desk.owner).put(SETUP, json=KEYS).status_code == 200

    new = bytes(range(32, 64))
    desk.cipher = CredentialCipher({2: new, 1: bytes(range(32))}, 2)
    assert _ready(desk.client(desk.owner)) == {"schwab": True, "fidelity": True}
    desk.cipher = CredentialCipher({2: new}, 2)
    assert _ready(desk.client(desk.owner)) == {"schwab": True, "fidelity": True}


def test_api_stub_is_loopback_only_and_refused_when_hosted():
    stub = {"PORTFOLIO_SNAPTRADE_API_STUB": "http://127.0.0.1:9/"}
    assert snaptrade_api_stub({}) is None
    assert snaptrade_api_stub(stub) == "http://127.0.0.1:9"
    for refused in (
        {**stub, "VERCEL": "1"},
        {"PORTFOLIO_SNAPTRADE_API_STUB": "https://example.com"},
        {"PORTFOLIO_SNAPTRADE_API_STUB": "http://127.0.0.1.example.com"},
    ):
        with pytest.raises(ProviderConfigurationError):
            snaptrade_api_stub(refused)


def test_fixture_mode_without_a_stand_in_never_loads_saved_keys(tmp_path):
    desk = Desk(tmp_path, _cipher())
    assert desk.client(desk.owner).put(SETUP, json=KEYS).status_code == 200

    app = create_app(
        FixturePortfolioProvider(),
        configured_providers={},
        database_url=desk.url,
        credential_cipher=desk.cipher,
    )
    offline = desk.client(desk.owner, app)
    listing = offline.get("/api/connections").json()
    assert listing["configured"]["snaptrade"] is False
    assert listing["snaptrade_setup"]["can_edit"] is False
    assert offline.put(SETUP, json=KEYS).status_code == 503


def test_moving_to_a_new_encryption_key_never_overwrites_a_newer_save(tmp_path):
    cipher = _cipher()
    desk = Desk(tmp_path, cipher)
    assert desk.client(desk.owner).put(SETUP, json=KEYS).status_code == 200
    db = owner_database(desk.url)
    newer = SnapTradeSettings(client_id="NEWER", consumer_key="newer-key")

    assert save_settings(db, cipher, KEYS_SETTINGS, replacing=99) is None
    assert save_settings(db, cipher, newer) == 2
    assert save_settings(db, cipher, KEYS_SETTINGS, replacing=1) is None
    assert stored_revision(db) == 2
