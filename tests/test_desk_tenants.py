import asyncio
from datetime import datetime, time, timedelta

import httpx
import pytest
from fastapi.testclient import TestClient

from portfolio_mcp.alert_recipients import VerifiedContact
from portfolio_mcp.api import create_app
from portfolio_mcp.auth import ClerkClaims, ClerkSettings, ClerkVerifier
from portfolio_mcp.connection_store import ConnectionStore
from portfolio_mcp.database import Database
from portfolio_mcp.desk_alerts import MAX_ATTEMPTS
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
        self.failures = 0

    async def send(self, recipient: str, title: str, body: str) -> None:
        if self.failures:
            self.failures -= 1
            raise ConnectionError("smtp down")
        self.sent.append((recipient, title))


class LegacySender:
    channel = "pushover"

    def __init__(self) -> None:
        self.sent: list[str] = []

    async def send(self, title: str, body: str) -> None:
        self.sent.append(title)


def bearer(subject: str) -> dict[str, str]:
    return {"Authorization": f"Bearer eyJ.{subject}.sig"}


class AllBars(desk.FakeBars):
    """Every symbol in the universe has the previous session's bar."""

    down = False
    skip: frozenset[str] = frozenset()

    def get_daily_bars(self, symbols, start, end):
        if self.down:
            raise TimeoutError("bars down")
        self.last = {s: desk.PREVIOUS for s in symbols if s not in self.skip}
        return super().get_daily_bars(symbols, start, end)


class CountingBars(AllBars):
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
    now = {"at": datetime.combine(desk.DAY, at_time, MARKET_TIME_ZONE)}
    users = UserStore(Database(url))
    owner = users.bind_owner(ISSUER, OWNER).id
    friend = users.invite(ISSUER, "user_friend").id
    idle = users.invite(ISSUER, "user_idle").id
    directory, mail, legacy = FakeDirectory(), FakeMail(), LegacySender()
    app = create_app(
        FixturePortfolioProvider(),
        database_url=url,
        clock=lambda: now["at"],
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
        "now": now,
        "url": url,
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
    paused = client.post("/api/jobs/tick", headers=bearer("user_friend"))
    assert paused.status_code == 409
    assert runs(client, "user_friend") == []

    opt_in(client, "user_friend")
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


class FailingBars(AllBars):
    down = True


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


MEMO = {
    "as_of": desk.PREVIOUS.isoformat(),
    "regime": "risk_on",
    "confidence": 0.7,
    "summary": "memo",
    "sources": ["https://fred.stlouisfed.org/series/VIXCLS"],
}


def schedule_strategy(
    client: TestClient, subject: str, user_id: str, symbol: str = "VTI"
) -> dict:
    saved = client.put(
        "/api/strategy-schedules/core",
        json={
            "strategy": "fixed_weights",
            "params": {"symbol": symbol, "weight": "0.5"},
            "run_at": "09:45",
            "active": True,
        },
        headers=bearer(subject),
    )
    assert saved.status_code == 200, saved.text
    revision = saved.json()["schedule"]["strategy_revision"]
    created = client.post(
        "/api/mandates",
        json={
            "strategy_id": "core",
            "strategy_revision": revision,
            **desk.mandate(symbol),
            "account_id": f"acct-{user_id[:8]}",
        },
        headers=bearer(subject),
    )
    assert created.status_code == 200, created.text
    return {
        "mandate_id": created.json()["mandate"]["id"],
        "strategy_revision": revision,
    }


def approve_pilot(client: TestClient, subject: str, schedule: dict) -> None:
    approved = client.put(
        "/api/pilot-schedules/core",
        json={**schedule, "trading_date": desk.DAY.isoformat()},
        headers=bearer(subject),
    )
    assert approved.status_code == 200, approved.text


def pilots(client: TestClient, subject: str) -> list[dict]:
    response = client.get("/api/pilot-schedules", headers=bearer(subject))
    return response.json()["pilot_schedules"]


def strategy_runs(client: TestClient, subject: str) -> list[dict]:
    return [run for run in runs(client, subject) if run["job"] == "strategy"]


def test_a_sync_outage_blocks_trading_but_not_other_work(tmp_path, monkeypatch) -> None:
    bars = AllBars()
    bars.down = True
    world = build_world(tmp_path, monkeypatch, time(9, 50), bars)
    client, friend = world["client"], world["ids"]["friend"]
    opt_in(client, "user_friend")
    schedule = schedule_strategy(client, "user_friend", friend, "SPY")
    approve_pilot(client, "user_friend", schedule)

    result = client.get("/api/jobs/tick", headers=CRON).json()

    assert result["jobs"]["sync_bars"] == {"failed": 1}
    assert {"refresh", "memo_check"} <= {r["job"] for r in runs(client, "user_friend")}
    assert strategy_runs(client, "user_friend") == []
    assert pilots(client, "user_friend")[0]["attempted_at"] is None

    # Bars come back only after the close: the dated pilot is missed, never replayed.
    bars.down = False
    world["now"]["at"] = datetime.combine(desk.DAY, time(16, 10), MARKET_TIME_ZONE)
    later = client.get("/api/jobs/tick", headers=CRON).json()

    assert later["jobs"]["sync_bars"] == {"ok": 1}
    assert [r["status"] for r in strategy_runs(client, "user_friend")] == ["missed"]
    assert pilots(client, "user_friend")[0]["attempted_at"] is None


def test_missing_bars_block_trading_alert_and_retry(tmp_path, monkeypatch) -> None:
    bars = AllBars()
    bars.skip = frozenset({"VTI"})
    world = build_world(tmp_path, monkeypatch, time(9, 50), bars)
    client = world["client"]
    opt_in(client, OWNER)
    schedule_strategy(client, OWNER, world["ids"]["owner"])

    first = client.get("/api/jobs/tick", headers=CRON).json()
    assert first["jobs"]["sync_bars"] == {"incomplete": 1}
    assert strategy_runs(client, OWNER) == []
    alerts = client.get(
        "/api/jobs/alerts",
        params={"trading_date": desk.DAY.isoformat()},
        headers=bearer(OWNER),
    ).json()["alerts"]
    assert [a["code"] for a in alerts if a["job"] == "sync_bars"] == ["missing_bars"]

    bars.skip = frozenset()
    second = client.get("/api/jobs/tick", headers=CRON).json()
    assert second["jobs"]["sync_bars"] == {"ok": 1}
    assert len(strategy_runs(client, OWNER)) == 1


def test_a_manual_tick_shares_the_market_day_sync(tmp_path, monkeypatch) -> None:
    CountingBars.calls = 0
    world = build_world(tmp_path, monkeypatch, time(9, 0), CountingBars())
    client = world["client"]
    opt_in(client, "user_friend")

    manual = client.post("/api/jobs/tick", headers=bearer("user_friend")).json()
    calls = CountingBars.calls
    cron = client.get("/api/jobs/tick", headers=CRON).json()

    assert calls > 0 and CountingBars.calls == calls
    assert all(run["job"] != "sync_bars" for run in manual["ran"])
    assert "sync_bars" not in cron["jobs"]


def test_parallel_cron_and_manual_ticks_claim_each_job_once(
    tmp_path, monkeypatch
) -> None:
    world = build_world(tmp_path, monkeypatch, time(9, 50), AllBars())
    client = world["client"]
    for subject, key in ((OWNER, "owner"), ("user_friend", "friend")):
        opt_in(client, subject)
        schedule_strategy(client, subject, world["ids"][key])

    async def race() -> list[httpx.Response]:
        transport = httpx.ASGITransport(app=world["app"])
        async with httpx.AsyncClient(
            transport=transport, base_url="https://testserver"
        ) as http:
            return list(
                await asyncio.gather(
                    http.get("/api/jobs/tick", headers=CRON),
                    http.post("/api/jobs/tick", headers=bearer("user_friend")),
                    http.post("/api/jobs/tick", headers=bearer(OWNER)),
                )
            )

    assert [r.status_code for r in asyncio.run(race())] == [200, 200, 200]
    for subject in (OWNER, "user_friend"):
        claims = [(run["job"], run["key"]) for run in runs(client, subject)]
        assert len(claims) == len(set(claims))
        assert len(strategy_runs(client, subject)) == 1


def test_identical_names_stay_separate_per_user(tmp_path, monkeypatch) -> None:
    world = build_world(tmp_path, monkeypatch, time(9, 50), AllBars())
    client, app = world["client"], world["app"]
    subjects = {OWNER: "owner", "user_friend": "friend"}
    for subject, key in subjects.items():
        opt_in(client, subject)
        schedule_strategy(client, subject, world["ids"][key])
    client.get("/api/jobs/tick", headers=CRON)

    for subject, key in subjects.items():
        token = client.post(
            "/api/bot-tokens",
            json={"name": "macro-bot", "role": "macro"},
            headers=bearer(subject),
        ).json()["token"]
        memo = {**MEMO, "summary": f"memo for {key}"}
        written = client.post(
            "/api/memos/macro", json=memo, headers={"Authorization": f"Bearer {token}"}
        )
        assert written.status_code == 201, written.text
        services = app.state.services_for(world["ids"][key])
        services.alerts.raise_alert(desk.DAY, "strategy", "core", "failed", "x")

    for subject, key in subjects.items():
        assert [r["key"] for r in strategy_runs(client, subject)] == ["core"]
        memos = client.get("/api/memos", headers=bearer(subject)).json()["memos"]
        assert [m["summary"] for m in memos] == [f"memo for {key}"]
        alerts = app.state.services_for(world["ids"][key]).alerts.list(desk.DAY)
        mine = [(a["job"], a["key"], a["code"]) for a in alerts]
        assert mine.count(("strategy", "core", "x")) == 1


def test_bot_tokens_revoke_and_log_only_within_their_owner(world) -> None:
    client = world["client"]
    created = client.post(
        "/api/bot-tokens",
        json={"name": "macro-bot", "role": "macro"},
        headers=bearer("user_friend"),
    ).json()
    token_id, bot = (
        created["bot_token"]["id"],
        {"Authorization": f"Bearer {created['token']}"},
    )
    assert client.post("/api/memos/macro", json=MEMO, headers=bot).status_code == 201

    revoke = f"/api/bot-tokens/{token_id}/revoke"
    assert client.post(revoke, headers=bearer(OWNER)).status_code == 404
    assert client.post("/api/memos/macro", json=MEMO, headers=bot).status_code == 201
    owner_calls = client.get("/api/bot-token-calls", headers=bearer(OWNER)).json()
    friend_calls = client.get(
        "/api/bot-token-calls", headers=bearer("user_friend")
    ).json()
    assert owner_calls["calls"] == []
    assert len(friend_calls["calls"]) == 2

    assert client.post(revoke, headers=bearer("user_friend")).status_code == 200
    assert client.post("/api/memos/macro", json=MEMO, headers=bot).status_code == 401


def test_bots_get_503_when_admission_is_misconfigured(world, monkeypatch) -> None:
    created = (
        world["client"]
        .post(
            "/api/bot-tokens",
            json={"name": "macro-bot", "role": "macro"},
            headers=bearer("user_friend"),
        )
        .json()
    )
    monkeypatch.setenv("PORTFOLIO_ADMISSION_MODE", "everyone")
    closed = TestClient(
        create_app(
            FixturePortfolioProvider(), database_url=world["url"], clerk=FakeClerk()
        ),
        base_url="https://testserver",
    )
    response = closed.post(
        "/api/memos/macro",
        json=MEMO,
        headers={"Authorization": f"Bearer {created['token']}"},
    )
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "admission_not_configured"


def test_failed_email_is_retried_to_the_verified_address(world) -> None:
    client, app = world["client"], world["app"]
    opt_in(client, "user_friend", email=True)
    world["mail"].failures = 1
    friend = app.state.services_for(world["ids"]["friend"])
    friend.alerts.raise_alert(desk.DAY, "tick", "", "failed", "calendar_unavailable")

    asyncio.run(friend.alerts.deliver(desk.DAY))
    failed = friend.alerts.list(desk.DAY)[0]
    assert (failed["attempts"], failed["last_error"]) == (1, "ConnectionError")

    asyncio.run(app.state.services_for(world["ids"]["friend"]).alerts.deliver(desk.DAY))
    assert world["mail"].sent == [("friend@example.test", failed["title"])]


def test_a_suppressed_alert_is_given_up_at_once(world) -> None:
    client, app = world["client"], world["app"]
    opt_in(client, "user_friend", email=True)
    world["directory"].contacts["user_friend"] = None
    friend = app.state.services_for(world["ids"]["friend"])
    friend.alerts.raise_alert(desk.DAY, "tick", "", "failed", "calendar_unavailable")

    asyncio.run(friend.alerts.deliver(desk.DAY))

    alert = friend.alerts.list(desk.DAY)[0]
    assert (alert["attempts"], alert["last_error"]) == (MAX_ATTEMPTS, "suppressed")


def test_a_new_address_gets_no_backlog(world) -> None:
    client, app = world["client"], world["app"]
    friend_id = world["ids"]["friend"]
    opt_in(client, "user_friend", email=True)
    old = app.state.services_for(friend_id)
    old.alerts.raise_alert(desk.DAY, "tick", "", "failed", "calendar_unavailable")

    world["now"]["at"] += timedelta(minutes=1)
    world["directory"].contacts["user_friend"] = VerifiedContact(
        "idn_new", "new@example.test"
    )
    current = client.get("/api/desk/preferences", headers=bearer("user_friend"))
    version = current.json()["preferences"]["version"]
    for email in (False, True):
        saved = client.put(
            "/api/desk/preferences",
            json={
                "automation_enabled": False,
                "email_alerts_enabled": email,
                "version": version,
            },
            headers=bearer("user_friend"),
        )
        assert saved.status_code == 200, saved.text
        version = saved.json()["preferences"]["version"]

    new = app.state.services_for(friend_id)
    asyncio.run(new.alerts.deliver(desk.DAY))
    assert world["mail"].sent == []

    new.alerts.raise_alert(desk.DAY, "sync_bars", "", "failed", "TimeoutError")
    asyncio.run(new.alerts.deliver(desk.DAY))
    assert [recipient for recipient, _ in world["mail"].sent] == ["new@example.test"]


def test_users_list_shows_every_user(world, monkeypatch, capsys) -> None:
    from portfolio_mcp.users import main

    monkeypatch.setenv("PORTFOLIO_DATABASE_URL", world["url"])
    assert main(["list"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert [line.split("\t")[1:] for line in lines] == [
        [OWNER, "owner", "enabled"],
        ["user_friend", "invited", "enabled"],
        ["user_idle", "invited", "enabled"],
    ]


def test_mandate_run_ids_are_tenant_namespaced() -> None:
    from portfolio_mcp.desk_jobs import StrategySchedule, _run_id

    schedule = StrategySchedule.__new__(StrategySchedule)
    object.__setattr__(schedule, "strategy_id", "core")
    assert _run_id(desk.DAY, schedule) == f"{desk.DAY}:core"
    tenant = "0b5e9e3c-8f6f-4a8e-9c62-1f0c7a2d9b11"
    namespaced = _run_id(desk.DAY, schedule, tenant)
    assert len(namespaced) <= 64 and namespaced != _run_id(desk.DAY, schedule)
    assert namespaced != _run_id(desk.DAY, schedule, tenant.replace("0b", "1c"))
