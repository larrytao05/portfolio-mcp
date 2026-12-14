import asyncio
import smtplib
import ssl
from datetime import date

import httpx
import pytest

from portfolio_mcp.desk_alerts import (
    MAX_ATTEMPTS,
    PUSHOVER_URL,
    DeskAlerts,
    EmailSender,
    PushoverSender,
    alert_sender_from_environment,
    run_alerts,
)
from portfolio_mcp.provider import ProviderConfigurationError
from tests.tenant_support import owner_database

DAY = date(2026, 9, 11)


class Sender:
    channel = "fake"

    def __init__(self, fail: bool = False) -> None:
        self.sent: list[str] = []
        self.fail = fail

    async def send(self, title: str, body: str) -> None:
        if self.fail:
            raise ConnectionError
        self.sent.append(title)


def run(status: str, detail: dict, job: str = "strategy", key: str = "core") -> dict:
    return {
        "trading_date": DAY.isoformat(),
        "job": job,
        "key": key,
        "status": status,
        "detail": detail,
    }


def alerts(tmp_path, sender: Sender | None) -> DeskAlerts:
    database = owner_database(f"sqlite:///{tmp_path / 'alerts.db'}")
    return DeskAlerts(database, sender)


@pytest.mark.parametrize(
    ("status", "detail", "expected"),
    [
        ("ok", {}, []),
        ("skipped", {"code": "bar_provider_unavailable"}, []),
        ("missed", {"code": "market_closed"}, []),
        ("halted", {"code": "stale_data"}, [("halted", "stale_data")]),
        ("halted", {"code": "unknown_order"}, [("halted", "unknown_order")]),
        (
            "halted",
            {"code": "drawdown_limit_reached"},
            [("breaker", "drawdown_limit_reached")],
        ),
        (
            "halted",
            {
                "code": "unknown_order",
                "runs": [
                    {"breaker": "unknown_order"},
                    {"breaker": "daily_loss_limit_reached"},
                    {"breaker": None, "orders": []},
                ],
            },
            [("halted", "unknown_order"), ("breaker", "daily_loss_limit_reached")],
        ),
        ("failed", {"code": "RuntimeError"}, [("failed", "RuntimeError")]),
        (
            "refused",
            {"runs": [{"orders": [{"code": "kill_switch_active"}]}]},
            [],
        ),
        (
            "refused",
            {"runs": [{"orders": [{"code": "daily_loss_limit_reached"}]}]},
            [("breaker", "daily_loss_limit_reached")],
        ),
    ],
)
def test_only_halts_breakers_and_failures_alert(status, detail, expected) -> None:
    assert run_alerts(run(status, detail)) == expected


def test_the_same_cause_alerts_once_and_is_sent_once(tmp_path) -> None:
    sender = Sender()
    desk = alerts(tmp_path, sender)
    for _ in range(2):
        desk.raise_for_run(run("halted", {"code": "stale_data"}))
        asyncio.run(desk.deliver(DAY))
    assert len(sender.sent) == 1 and "strategy core (stale_data)" in sender.sent[0]
    assert [a["attempts"] for a in desk.list(DAY)] == [1]


def test_reconcile_failures_alert_once_a_day_not_once_a_minute(tmp_path) -> None:
    desk = alerts(tmp_path, None)
    for minute in ("09:46", "09:51"):
        desk.raise_for_run(run("failed", {"code": "TimeoutError"}, "reconcile", minute))
    assert len(desk.list(DAY)) == 1


def test_a_failing_sender_is_retried_then_given_up_on(tmp_path) -> None:
    sender = Sender(fail=True)
    desk = alerts(tmp_path, sender)
    desk.raise_for_run(run("failed", {"code": "RuntimeError"}))
    for _ in range(MAX_ATTEMPTS + 2):
        asyncio.run(desk.deliver(DAY))
    (alert,) = desk.list(DAY)
    assert (alert["attempts"], alert["sent_at"], alert["last_error"]) == (
        MAX_ATTEMPTS,
        None,
        "ConnectionError",
    )


def test_one_tick_spends_one_attempt_however_many_jobs_it_runs(tmp_path) -> None:
    desk = alerts(tmp_path, Sender(fail=True))
    desk.raise_for_run(run("failed", {"code": "RuntimeError"}))
    tried: set[int] = set()
    for _ in range(3):
        asyncio.run(desk.deliver(DAY, tried))
    assert [a["attempts"] for a in desk.list(DAY)] == [1]


def test_email_checks_the_mail_server_certificate(monkeypatch) -> None:
    seen: list[ssl.SSLContext | None] = []

    class Server:
        def __init__(self, *args, context=None, **kwargs) -> None:
            seen.append(context)

        def __enter__(self):
            return self

        def __exit__(self, *args) -> None:
            pass

        def starttls(self, context=None) -> None:
            seen.append(context)

        def login(self, *args) -> None:
            pass

        def send_message(self, message) -> None:
            pass

    monkeypatch.setattr(smtplib, "SMTP", Server)
    monkeypatch.setattr(smtplib, "SMTP_SSL", Server)
    for port in (587, 465):
        sender = EmailSender("smtp.example.com", port, "u", "p", "a@x.co", "b@x.co")
        asyncio.run(sender.send("title", "body"))
    checked = [context for context in seen if context is not None]
    assert len(checked) == 2
    assert all(c.verify_mode == ssl.CERT_REQUIRED and c.check_hostname for c in checked)


def test_without_a_channel_alerts_are_stored_unsent(tmp_path) -> None:
    desk = alerts(tmp_path, None)
    desk.raise_for_run(run("halted", {"code": "unknown_order"}))
    asyncio.run(desk.deliver(DAY))
    (alert,) = desk.list(DAY)
    assert desk.channel is None and alert["sent_at"] is None


def test_channel_comes_from_the_environment() -> None:
    assert alert_sender_from_environment({}) is None
    pushover = {"ALERT_PUSHOVER_APP_TOKEN": "a", "ALERT_PUSHOVER_USER_KEY": "u"}
    email = {
        "ALERT_SMTP_HOST": "smtp.example.com",
        "ALERT_SMTP_USERNAME": "desk@example.com",
        "ALERT_SMTP_PASSWORD": "p",
        "ALERT_EMAIL_TO": "owner@example.com",
    }
    assert isinstance(alert_sender_from_environment(pushover), PushoverSender)
    assert isinstance(alert_sender_from_environment(email), EmailSender)
    transport_only = {k: v for k, v in email.items() if k != "ALERT_EMAIL_TO"}
    assert alert_sender_from_environment(transport_only) is None
    assert isinstance(
        alert_sender_from_environment({**pushover, **transport_only}), PushoverSender
    )
    for broken in (
        {"ALERT_PUSHOVER_APP_TOKEN": "a"},
        {**pushover, **email},
        {**email, "ALERT_SMTP_PORT": "smtp"},
    ):
        with pytest.raises(ProviderConfigurationError):
            alert_sender_from_environment(broken)


def test_pushover_posts_a_high_priority_message_and_raises_on_refusal() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200 if len(seen) == 1 else 400, json={})

    sender = PushoverSender("app", "user", httpx.MockTransport(handler))
    asyncio.run(sender.send("Trading desk HALTED", "body"))
    assert str(seen[0].url) == PUSHOVER_URL
    assert b"priority=1" in seen[0].content and b"user=user" in seen[0].content
    with pytest.raises(httpx.HTTPStatusError):
        asyncio.run(sender.send("again", "body"))
