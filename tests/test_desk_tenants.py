import asyncio
from datetime import datetime, time

import pytest
from fastapi.testclient import TestClient

from portfolio_mcp.alert_recipients import VerifiedContact
from portfolio_mcp.api import create_app
from portfolio_mcp.auth import ClerkClaims, ClerkSettings, ClerkVerifier
from portfolio_mcp.connection_store import ConnectionStore
from portfolio_mcp.database import Database
from portfolio_mcp.fixtures import FixturePortfolioProvider
from portfolio_mcp.market_calendar import MARKET_TIME_ZONE
from portfolio_mcp.users import UserStore
from tests.test_verification_skill import load_helper

desk = load_helper("verify_desk_jobs")
ISSUER = "https://clerk.example.test"
OWNER = "user_owner"
CRON = {"Authorization": "Bearer cron-secret"}


class FakeClerk(ClerkVerifier):
    def __init__(self) -> None:
        super().__init__(
            ClerkSettings(ISSUER, frozenset({"https://desk.example.test"}), OWNER)
        )

    def verify(self, token: str) -> ClerkClaims:
        subject = token.split(".")[1]
        return ClerkClaims(ISSUER, subject, f"sess_{subject}")


class FakeDirectory:
    def __init__(self) -> None:
        self.contacts = {
            OWNER: VerifiedContact("idn_owner", "owner@example.test"),
            "user_friend": VerifiedContact("idn_friend", "friend@example.test"),
        }

    async def primary_contact(self, subject: str) -> VerifiedContact | None:
        return self.contacts.get(subject)


class FakeMail:
    channel = "email"

    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []

    async def send(self, recipient: str, title: str, body: str) -> None:
        self.sent.append((recipient, title))


class LegacySender:
    channel = "pushover"

    def __init__(self) -> None:
        self.sent: list[str] = []

    async def send(self, title: str, body: str) -> None:
        self.sent.append(title)


def bearer(subject: str) -> dict[str, str]:
    return {"Authorization": f"Bearer eyJ.{subject}.sig"}


class CountingBars(desk.FakeBars):
    calls = 0

    def get_daily_bars(self, symbols, start, end):
        CountingBars.calls += 1
        return super().get_daily_bars(symbols, start, end)


def link_paper_account(url: str, user_id: str) -> None:
    connections = ConnectionStore(Database(url).for_user(user_id))
    connection = f"fixture-{user_id[:8]}"
    connections.save_connection(connection, "fixture", "fixture", "fixture", True)
    connections.save_account_route(f"acct-{user_id[:8]}", connection, "upstream")


def build_world(tmp_path, monkeypatch, at_time=time(16, 40), bars=None, **options):
    monkeypatch.setenv("PORTFOLIO_ADMISSION_MODE", "invited")
    url = f"sqlite:///{tmp_path / 'portfolio.db'}"
    at = datetime.combine(desk.DAY, at_time, MARKET_TIME_ZONE)
    users = UserStore(Database(url))
    owner = users.bind_owner(ISSUER, OWNER).id
    friend = users.invite(ISSUER, "user_friend").id
    idle = users.invite(ISSUER, "user_idle").id
    directory, mail, legacy = FakeDirectory(), FakeMail(), LegacySender()
    app = create_app(
        FixturePortfolioProvider(),
        database_url=url,
        clock=lambda: at,
        clerk=FakeClerk(),
        cron_secret="cron-secret",
        strategies={"fixed_weights": desk.FixedWeights},
        contact_directory=directory,
        mail_transport=mail,
        alert_sender=legacy,
        daily_bar_provider=bars,
        **options,
    )
    for user_id in (owner, friend):
        link_paper_account(url, user_id)
    client = TestClient(app, base_url="https://testserver")
    return {
        "client": client,
        "app": app,
        "users": users,
        "ids": {"owner": owner, "friend": friend, "idle": idle},
        "directory": directory,
        "mail": mail,
        "legacy": legacy,
    }


@pytest.fixture
def world(tmp_path, monkeypatch):
    return build_world(tmp_path, monkeypatch)


def opt_in(client: TestClient, subject: str, email: bool = False) -> None:
    current = client.get("/api/desk/preferences", headers=bearer(subject)).json()
    response = client.put(
        "/api/desk/preferences",
        json={
            "automation_enabled": True,
            "email_alerts_enabled": email,
            "version": current["preferences"]["version"],
        },
        headers=bearer(subject),
    )
    assert response.status_code == 200, response.text


def runs(client: TestClient, subject: str) -> list[dict]:
    return client.get("/api/jobs/runs", headers=bearer(subject)).json()["runs"]


def test_cron_runs_each_opted_in_user_and_reports_only_counts(world) -> None:
    client = world["client"]
    opt_in(client, OWNER)
    opt_in(client, "user_friend")

    assert client.get("/api/jobs/tick").status_code == 401
    assert client.get("/api/jobs/tick", headers=bearer(OWNER)).status_code == 403
    result = client.get("/api/jobs/tick", headers=CRON).json()

    assert result["status"] == "ok"
    assert result["users"]["served"] == 2
    for user_id in world["ids"].values():
        assert user_id not in str(result)
    assert runs(client, OWNER) and runs(client, "user_friend")
    assert runs(client, "user_idle") == []


def test_disabled_users_are_skipped_and_cannot_tick(world) -> None:
    client = world["client"]
    opt_in(client, "user_friend")
    world["users"].set_enabled(world["ids"]["friend"], False)

    result = client.get("/api/jobs/tick", headers=CRON).json()

    assert result["users"]["served"] == 0
    assert client.post("/api/jobs/tick", headers=bearer("user_friend")).status_code in (
        401,
        403,
    )


def test_a_user_can_tick_only_their_own_desk(world) -> None:
    client = world["client"]
    response = client.post("/api/jobs/tick", headers=bearer("user_friend"))
    assert response.status_code == 200
    assert runs(client, "user_friend")
    assert runs(client, OWNER) == []


def test_alerts_reach_only_the_users_own_verified_address(world) -> None:
    client, app = world["client"], world["app"]
    opt_in(client, "user_friend", email=True)
    friend = app.state.services_for(world["ids"]["friend"])
    idle = app.state.services_for(world["ids"]["idle"])
    friend.alerts.raise_alert(desk.DAY, "tick", "", "failed", "calendar_unavailable")
    idle.alerts.raise_alert(desk.DAY, "tick", "", "failed", "calendar_unavailable")

    asyncio.run(friend.alerts.deliver(desk.DAY))
    asyncio.run(idle.alerts.deliver(desk.DAY))

    assert [recipient for recipient, _ in world["mail"].sent] == ["friend@example.test"]
    assert world["legacy"].sent == []
    assert idle.alerts.list(desk.DAY)[0]["sent_at"] is None


def test_a_changed_address_suppresses_delivery(world) -> None:
    client, app = world["client"], world["app"]
    opt_in(client, "user_friend", email=True)
    world["directory"].contacts["user_friend"] = VerifiedContact(
        "idn_new", "new@example.test"
    )
    friend = app.state.services_for(world["ids"]["friend"])
    friend.alerts.raise_alert(desk.DAY, "tick", "", "failed", "calendar_unavailable")

    asyncio.run(friend.alerts.deliver(desk.DAY))

    assert world["mail"].sent == []
    assert friend.alerts.list(desk.DAY)[0]["sent_at"] is None


def test_bot_tokens_belong_to_the_user_who_made_them(world) -> None:
    client = world["client"]
    created = client.post(
        "/api/bot-tokens",
        json={"name": "friend-macro", "role": "macro"},
        headers=bearer("user_friend"),
    )
    assert created.status_code == 201
    token = created.json()["token"]

    owner_tokens = client.get("/api/bot-tokens", headers=bearer(OWNER)).json()
    assert owner_tokens["bot_tokens"] == []
    bot = {"Authorization": f"Bearer {token}"}
    assert client.get("/api/bot-tokens", headers=bot).status_code == 403
    assert client.post("/api/jobs/tick", headers=bot).status_code == 403


def test_automation_needs_a_verified_paper_account_first(world) -> None:
    client = world["client"]
    response = client.put(
        "/api/desk/preferences",
        json={"automation_enabled": True, "email_alerts_enabled": False, "version": 0},
        headers=bearer("user_idle"),
    )
    assert response.status_code == 422
    assert "paper account" in response.json()["detail"]
    preferences = client.get("/api/desk/preferences", headers=bearer("user_idle"))
    assert preferences.json()["preferences"]["automation_enabled"] is False


def test_bars_sync_once_per_market_day_for_every_user(tmp_path, monkeypatch) -> None:
    CountingBars.calls = 0
    world = build_world(tmp_path, monkeypatch, time(9, 0), CountingBars())
    client = world["client"]
    opt_in(client, OWNER)
    opt_in(client, "user_friend")

    first = client.get("/api/jobs/tick", headers=CRON).json()
    calls = CountingBars.calls
    second = client.get("/api/jobs/tick", headers=CRON).json()

    assert first["jobs"]["sync_bars"] == {"ok": 1}
    assert calls > 0 and CountingBars.calls == calls
    assert "sync_bars" not in second["jobs"]
    for subject in (OWNER, "user_friend"):
        assert all(run["job"] != "sync_bars" for run in runs(client, subject))


def test_a_user_run_stops_at_the_deadline_and_resumes(world) -> None:
    friend = world["app"].state.services_for(world["ids"]["friend"])

    stopped = asyncio.run(friend.scheduler.tick(may_start=lambda: False))
    assert stopped["ran"] == [] and stopped["deferred"] > 0
    assert runs(world["client"], "user_friend") == []

    resumed = asyncio.run(friend.scheduler.tick())
    assert resumed["ran"] and "deferred" not in resumed


class FailingCalendar:
    async def sessions(self, start, end):
        raise RuntimeError("calendar down")


def test_a_calendar_outage_alerts_the_owner(tmp_path, monkeypatch) -> None:
    world = build_world(tmp_path, monkeypatch, market_calendar=FailingCalendar())
    client = world["client"]
    opt_in(client, OWNER)

    result = client.get("/api/jobs/tick", headers=CRON).json()

    assert result["status"] == "calendar_unavailable"
    alerts = client.get(
        "/api/jobs/alerts",
        params={"trading_date": desk.DAY.isoformat()},
        headers=bearer(OWNER),
    ).json()["alerts"]
    assert [alert["code"] for alert in alerts] == ["calendar_unavailable"]
    assert len(world["legacy"].sent) == 1


class FailingBars:
    def get_daily_bars(self, symbols, start, end):
        raise TimeoutError("bars down")


def test_a_failed_bar_sync_alerts_the_owner_and_retries(tmp_path, monkeypatch) -> None:
    world = build_world(tmp_path, monkeypatch, time(9, 0), FailingBars())
    client = world["client"]
    opt_in(client, OWNER)

    first = client.get("/api/jobs/tick", headers=CRON).json()
    second = client.get("/api/jobs/tick", headers=CRON).json()

    assert first["jobs"]["sync_bars"] == {"failed": 1}
    assert second["jobs"]["sync_bars"] == {"failed": 1}
    alerts = client.get(
        "/api/jobs/alerts",
        params={"trading_date": desk.DAY.isoformat()},
        headers=bearer(OWNER),
    ).json()["alerts"]
    synced = [a["code"] for a in alerts if a["job"] == "sync_bars"]
    assert synced == ["TimeoutError"]
    assert world["legacy"].sent
