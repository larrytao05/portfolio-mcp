import sqlite3
from datetime import UTC, date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from alembic import command
from portfolio_mcp.admission import AdmissionPolicy
from portfolio_mcp.alert_recipients import VerifiedContact
from portfolio_mcp.api import create_app
from portfolio_mcp.auth import require_user
from portfolio_mcp.database import Database, _alembic_config
from portfolio_mcp.desk_preferences import (
    DeskPreferenceStore,
    DispatchCursorStore,
    EligibleDeskUsers,
    PreferenceConflictError,
)
from portfolio_mcp.fixtures import FixturePortfolioProvider
from portfolio_mcp.users import UserStore

ISSUER = "https://accounts.google.com"


class Directory:
    def __init__(self) -> None:
        self.contacts: dict[str, VerifiedContact | None] = {}
        self.down = False

    async def primary_contact(self, subject: str) -> VerifiedContact | None:
        if self.down:
            raise RuntimeError("directory unavailable")
        return self.contacts.get(subject)


@pytest.fixture
def desk(tmp_path):
    url = f"sqlite:///{tmp_path / 'portfolio.db'}"
    directory = Directory()
    app = create_app(
        FixturePortfolioProvider(), database_url=url, contact_directory=directory
    )
    users = UserStore(Database(url))
    a = users.invite(ISSUER, "user_a").id
    b = users.invite(ISSUER, "user_b").id
    client = TestClient(app)

    def act_as(user_id: str) -> TestClient:
        app.dependency_overrides[require_user] = lambda: user_id
        return client

    return act_as, directory, a, b, url


def test_new_users_start_paused_without_a_destination(desk) -> None:
    act_as, _, a, _, _ = desk
    body = act_as(a).get("/api/desk/preferences").json()["preferences"]
    assert body == {
        "automation_enabled": False,
        "email_alerts_enabled": False,
        "contact": None,
        "version": 0,
        "updated_at": None,
    }


def test_opting_in_stores_the_verified_reference_per_user(desk) -> None:
    act_as, directory, a, b, _ = desk
    directory.contacts["user_a"] = VerifiedContact("idn_a", "alice@example.com")
    saved = act_as(a).put(
        "/api/desk/preferences",
        json={"automation_enabled": False, "email_alerts_enabled": True, "version": 0},
    )
    assert saved.status_code == 200
    body = saved.json()["preferences"]
    assert body["contact"] == {"masked": "a***@example.com", "status": "verified"}
    assert "alice@example.com" not in saved.text

    other = act_as(b).get("/api/desk/preferences").json()["preferences"]
    assert other["automation_enabled"] is False and other["contact"] is None


def test_a_browser_supplied_recipient_is_rejected(desk) -> None:
    act_as, _, a, _, _ = desk
    response = act_as(a).put(
        "/api/desk/preferences",
        json={
            "automation_enabled": False,
            "email_alerts_enabled": True,
            "version": 0,
            "recipient": "attacker@example.com",
        },
    )
    assert response.status_code == 422


def test_opt_in_needs_a_verified_address_and_a_reachable_directory(desk) -> None:
    act_as, directory, a, _, _ = desk
    payload = {"automation_enabled": False, "email_alerts_enabled": True, "version": 0}
    assert act_as(a).put("/api/desk/preferences", json=payload).status_code == 422
    directory.down = True
    assert act_as(a).put("/api/desk/preferences", json=payload).status_code == 503


def test_a_changed_address_is_reported_and_stale_versions_conflict(desk) -> None:
    act_as, directory, a, _, _ = desk
    directory.contacts["user_a"] = VerifiedContact("idn_a", "alice@example.com")
    client = act_as(a)
    payload = {"automation_enabled": False, "email_alerts_enabled": True, "version": 0}
    assert client.put("/api/desk/preferences", json=payload).status_code == 200
    assert client.put("/api/desk/preferences", json=payload).status_code == 409

    directory.contacts["user_a"] = VerifiedContact("idn_new", "alice@new.example")
    contact = client.get("/api/desk/preferences").json()["preferences"]["contact"]
    assert contact["status"] == "changed"


def test_scheduler_sees_only_enabled_admitted_opted_in_users(desk) -> None:
    _, _, a, b, url = desk
    database = Database(url)
    users = UserStore(database)

    def opt_in(user_id: str) -> None:
        DeskPreferenceStore(database.for_user(user_id)).save(
            automation_enabled=True,
            email_alerts_enabled=False,
            verified_destination_ref=None,
            version=0,
        )

    for user_id in (a, b):
        opt_in(user_id)
    signup = users.admit_open(ISSUER, "user_open").id
    opt_in(signup)

    invited = EligibleDeskUsers(database, AdmissionPolicy("invited"))
    assert list(invited.eligible()) == sorted([a, b])
    assert not invited.still_eligible(signup)
    assert signup in EligibleDeskUsers(database, AdmissionPolicy("open")).eligible()
    assert not EligibleDeskUsers(database, AdmissionPolicy("owner_only")).eligible()
    assert not EligibleDeskUsers(database, AdmissionPolicy(None)).eligible()

    users.set_enabled(b, False)
    assert list(invited.eligible()) == [a]
    assert not invited.still_eligible(b)

    with pytest.raises(PreferenceConflictError):
        DeskPreferenceStore(database.for_user(a)).save(
            automation_enabled=False,
            email_alerts_enabled=False,
            verified_destination_ref=None,
            version=0,
        )


def test_dispatch_cursor_persists_the_last_served_user(tmp_path) -> None:
    database = Database(f"sqlite:///{tmp_path / 'cursor.db'}")
    cursor = DispatchCursorStore(database)
    assert cursor.last_served() is None
    cursor.mark_served("user-1")
    cursor.mark_served("user-2")
    assert DispatchCursorStore(database).last_served() == "user-2"


def test_a_killed_bar_sync_is_retried_after_its_lease(tmp_path) -> None:
    now = {"at": datetime(2026, 12, 15, 14, 0, tzinfo=UTC)}
    url = f"sqlite:///{tmp_path / 'portfolio.db'}"
    cursor = DispatchCursorStore(Database(url, clock=lambda: now["at"]))
    day, lease = date(2026, 12, 15), timedelta(seconds=90)

    assert cursor.claim_bar_sync(day, lease) == "claimed"
    # The claimant was killed before finishing or releasing.
    assert cursor.claim_bar_sync(day, lease) == "busy"
    now["at"] += timedelta(seconds=91)
    assert cursor.claim_bar_sync(day, lease) == "claimed"
    cursor.finish_bar_sync(day)
    assert cursor.claim_bar_sync(day, lease) == "done"
    assert cursor.claim_bar_sync(day + timedelta(days=1), lease) == "claimed"


def test_the_migration_carries_forward_todays_bar_sync(tmp_path) -> None:
    path = tmp_path / "legacy.sqlite"
    config = _alembic_config(f"sqlite:///{path}")
    command.upgrade(config, "20261214_0032")
    stamp = datetime(2026, 12, 15, 13, 30, tzinfo=UTC).isoformat()
    with sqlite3.connect(path) as connection:
        connection.execute(
            "INSERT INTO users (id, issuer, subject, enabled, is_legacy_owner, "
            "created_at) VALUES ('u1', 'https://clerk', 'larry', 1, 1, ?)",
            (stamp,),
        )
        for day, status, detail in (
            ("2026-12-14", "ok", '{"missing_symbols": []}'),
            ("2026-12-15", "failed", "{}"),
        ):
            connection.execute(
                "INSERT INTO desk_job_runs (user_id, trading_date, job, key, "
                "scheduled_for, started_at, status, detail_json) "
                "VALUES ('u1', ?, 'sync_bars', '', ?, ?, ?, ?)",
                (day, stamp, stamp, status, detail),
            )
    command.upgrade(config, "head")
    with sqlite3.connect(path) as connection:
        assert connection.execute(
            "SELECT name, bars_synced_on FROM desk_dispatch_cursor"
        ).fetchall() == [("desk_tick", "2026-12-14")]


def test_the_migration_resyncs_after_an_incomplete_legacy_sync(tmp_path) -> None:
    path = tmp_path / "legacy.sqlite"
    config = _alembic_config(f"sqlite:///{path}")
    command.upgrade(config, "20261214_0032")
    stamp = datetime(2026, 12, 15, 13, 30, tzinfo=UTC).isoformat()
    with sqlite3.connect(path) as connection:
        connection.execute(
            "INSERT INTO users (id, issuer, subject, enabled, is_legacy_owner, "
            "created_at) VALUES ('u1', 'https://clerk', 'larry', 1, 1, ?)",
            (stamp,),
        )
        connection.execute(
            "INSERT INTO desk_job_runs (user_id, trading_date, job, key, "
            "scheduled_for, started_at, status, detail_json) VALUES ('u1', "
            "'2026-12-15', 'sync_bars', '', ?, ?, 'ok', ?)",
            (stamp, stamp, '{"missing_symbols": ["VTI"]}'),
        )
    command.upgrade(config, "head")
    with sqlite3.connect(path) as connection:
        assert connection.execute("SELECT * FROM desk_dispatch_cursor").fetchall() == []
