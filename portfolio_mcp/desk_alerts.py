"""Urgent alerts raised by the scheduled desk jobs.

Plain code: the job that halts or fails records the alert and sends it itself,
so it reaches the owner whether or not any bot runs. The channel is set only by
environment variables; no route changes it.
"""

import asyncio
import os
import smtplib
import ssl
from collections.abc import Callable, Mapping
from datetime import date, timedelta
from email.message import EmailMessage
from typing import Protocol

import httpx
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from portfolio_mcp.alert_recipients import AlertSuppressedError
from portfolio_mcp.portfolio_risk import (
    DAILY_LOSS_LIMIT_REACHED,
    DRAWDOWN_LIMIT_REACHED,
    RISK_STATE_UNAVAILABLE,
)
from portfolio_mcp.provider import ProviderConfigurationError
from portfolio_mcp.schema import DeskAlertRecord
from portfolio_mcp.tenancy import ScopedDatabase

BREAKERS = {DAILY_LOSS_LIMIT_REACHED, DRAWDOWN_LIMIT_REACHED, RISK_STATE_UNAVAILABLE}
JOB_NOT_FINISHED = "job_not_finished"
CALENDAR_UNAVAILABLE = "calendar_unavailable"
# The hosted function is cut off after 60 seconds, so a job still running after
# this long was killed mid-run and will not be retried that day.
STUCK_AFTER = timedelta(minutes=15)
MAX_ATTEMPTS = 5
PUSHOVER_URL = "https://api.pushover.net/1/messages.json"
_TIMEOUT = 10
_HEADLINE = {"halted": "HALTED", "breaker": "RISK LIMIT", "failed": "FAILED"}

Detail = dict[str, object]


class AlertSender(Protocol):
    channel: str

    async def send(self, title: str, body: str) -> None: ...


class PushoverSender:
    channel = "pushover"

    def __init__(
        self,
        app_token: str,
        user_key: str,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._app_token = app_token
        self._user_key = user_key
        self._transport = transport

    async def send(self, title: str, body: str) -> None:
        async with httpx.AsyncClient(
            timeout=_TIMEOUT, transport=self._transport
        ) as client:
            response = await client.post(
                PUSHOVER_URL,
                data={
                    "token": self._app_token,
                    "user": self._user_key,
                    "title": title,
                    "message": body,
                    # High priority: shown even during the phone's quiet hours.
                    "priority": "1",
                },
            )
        response.raise_for_status()


class EmailSender:
    channel = "email"

    def __init__(
        self,
        host: str,
        port: int,
        username: str,
        password: str,
        sender: str,
        recipient: str,
    ) -> None:
        self._host = host
        self._port = port
        self._username = username
        self._password = password
        self._sender = sender
        self._recipient = recipient

    async def send(self, title: str, body: str) -> None:
        await asyncio.to_thread(self._send, title, body)

    def _send(self, title: str, body: str) -> None:
        message = EmailMessage()
        message["Subject"] = title
        message["From"] = self._sender
        message["To"] = self._recipient
        message.set_content(body)
        # smtplib alone does not check the server's certificate.
        verified = ssl.create_default_context()
        if self._port == 465:
            server = smtplib.SMTP_SSL(
                self._host, self._port, timeout=_TIMEOUT, context=verified
            )
        else:
            server = smtplib.SMTP(self._host, self._port, timeout=_TIMEOUT)
        with server:
            if self._port != 465:
                server.starttls(context=verified)
            server.login(self._username, self._password)
            server.send_message(message)


def alert_sender_from_environment(
    environment: Mapping[str, str] | None = None,
) -> AlertSender | None:
    """The configured channel, or None. Half a configuration is an error."""
    source = os.environ if environment is None else environment
    pushover = ("ALERT_PUSHOVER_APP_TOKEN", "ALERT_PUSHOVER_USER_KEY")
    email = (
        "ALERT_SMTP_HOST",
        "ALERT_SMTP_USERNAME",
        "ALERT_SMTP_PASSWORD",
        "ALERT_EMAIL_TO",
    )
    # SMTP without ALERT_EMAIL_TO is only the per-user mail transport.
    configured = {
        pushover: any(source.get(n) for n in pushover),
        email: bool(source.get("ALERT_EMAIL_TO")),
    }
    chosen = [names for names in (pushover, email) if configured[names]]
    if not chosen:
        return None
    if len(chosen) > 1:
        raise ProviderConfigurationError(
            "Configure one alert channel: Pushover or email, not both"
        )
    missing = [name for name in chosen[0] if not source.get(name)]
    if missing:
        raise ProviderConfigurationError(
            f"Missing required alert configuration: {', '.join(missing)}"
        )
    if chosen[0] is pushover:
        return PushoverSender(source[pushover[0]], source[pushover[1]])
    try:
        port = int(source.get("ALERT_SMTP_PORT") or 587)
    except ValueError as error:
        raise ProviderConfigurationError("ALERT_SMTP_PORT must be a number") from error
    return EmailSender(
        source["ALERT_SMTP_HOST"],
        port,
        source["ALERT_SMTP_USERNAME"],
        source["ALERT_SMTP_PASSWORD"],
        source.get("ALERT_EMAIL_FROM") or source["ALERT_SMTP_USERNAME"],
        source["ALERT_EMAIL_TO"],
    )


def run_alerts(run: Detail) -> list[tuple[str, str]]:
    """Each (kind, code) a finished job run must alert on, one per cause."""
    detail = run["detail"] if isinstance(run["detail"], dict) else {}
    code = detail.get("code")
    if run["status"] == "failed":
        return [("failed", str(code or "failed"))]
    mandate_runs = detail.get("runs") or []
    codes: list[object] = []
    if run["status"] == "halted":
        # A strategy can halt for a different reason on each of its mandates.
        codes = [code or "halted"]
        codes += [item.get("breaker") or item.get("code") for item in mandate_runs]
    # A limit that trips at the guard, after planning, leaves the run "refused".
    codes += [
        order.get("code")
        for item in mandate_runs
        for order in item.get("orders") or []
        if order.get("code") in BREAKERS
    ]
    causes = dict.fromkeys(str(item) for item in codes if item)
    return [("breaker" if item in BREAKERS else "halted", item) for item in causes]


def _facts(detail: Detail) -> list[str]:
    facts: list[str] = []
    if detail.get("stale_symbols"):
        facts.append(
            f"Stale symbols: {', '.join(map(str, detail['stale_symbols']))}; "  # type: ignore[arg-type]
            f"expected the {detail.get('expected_bar_date')} bar."
        )
    for mandate_run in detail.get("runs") or []:  # type: ignore[union-attr]
        reason = mandate_run.get("breaker") or mandate_run.get("code")
        if reason:
            facts.append(f"Mandate {mandate_run.get('mandate_id')}: {reason}.")
        if mandate_run.get("unknown_orders"):
            facts.append(
                "Orders with unknown outcome: "
                f"{', '.join(map(str, mandate_run['unknown_orders']))}."
            )
    return facts


def _alert(record: DeskAlertRecord) -> Detail:
    return {
        "trading_date": record.trading_date.isoformat(),
        "job": record.job,
        "key": record.key,
        "code": record.code,
        "kind": record.kind,
        "title": record.title,
        "body": record.body,
        "created_at": record.created_at.isoformat(),
        "attempts": record.attempts,
        "sent_at": record.sent_at.isoformat() if record.sent_at else None,
        "channel": record.channel,
        "last_error": record.last_error,
    }


class DeskAlerts:
    def __init__(
        self,
        database: ScopedDatabase,
        sender: AlertSender | None = None,
        *,
        resolve_sender: Callable[[], AlertSender | None] | None = None,
    ) -> None:
        self._db = database
        self._sender = sender
        # Re-read per use: a user's destination follows their saved preferences.
        self._resolve = resolve_sender

    def _current(self) -> AlertSender | None:
        return self._resolve() if self._resolve is not None else self._sender

    @property
    def channel(self) -> str | None:
        sender = self._current()
        return sender.channel if sender is not None else None

    def raise_for_run(self, run: Detail) -> None:
        detail = run["detail"] if isinstance(run["detail"], dict) else {}
        # Reconcile runs are keyed by minute: one alert per day for each cause.
        key = "" if run["job"] == "reconcile" else str(run["key"])
        for alert in run_alerts(run):
            self.raise_alert(
                date.fromisoformat(str(run["trading_date"])),
                str(run["job"]),
                key,
                *alert,
                _facts(detail),
            )

    def raise_alert(
        self,
        day: date,
        job: str,
        key: str,
        kind: str,
        code: str,
        facts: list[str] | None = None,
    ) -> None:
        """Records an alert once per job, day and cause; repeats are dropped."""
        name = f"{job} {key}" if key else job
        lines = [
            f"{day.isoformat()}: {name} {kind} with {code}.",
            *(facts or []),
            f"Runs: /api/jobs/runs?trading_date={day.isoformat()}",
        ]
        try:
            with self._db.sessions.begin() as session:
                session.add(
                    DeskAlertRecord(
                        trading_date=day,
                        job=job,
                        key=key,
                        code=code[:64],
                        kind=kind,
                        title=f"Trading desk {_HEADLINE[kind]}: {name} ({code})"[:200],
                        body="\n".join(lines),
                        created_at=self._db.now(),
                        attempts=0,
                    )
                )
        except IntegrityError:
            pass

    async def deliver(self, day: date, tried: set[int] | None = None) -> None:
        """Sends the day's unsent alerts; a failed send is retried on later ticks.

        `tried` holds the alerts one tick has already attempted, so a tick that
        runs several jobs spends one attempt on each alert, not one per job.
        """
        sender = self._current()
        if sender is None:
            return
        tried = set() if tried is None else tried
        with self._db.sessions() as session:
            pending = session.execute(
                select(
                    DeskAlertRecord.id,
                    DeskAlertRecord.attempts,
                    DeskAlertRecord.title,
                    DeskAlertRecord.body,
                    DeskAlertRecord.created_at,
                )
                .where(
                    DeskAlertRecord.trading_date == day,
                    DeskAlertRecord.sent_at.is_(None),
                    DeskAlertRecord.attempts < MAX_ATTEMPTS,
                )
                .order_by(DeskAlertRecord.id)
            ).all()
        not_before = getattr(sender, "not_before", None)
        for alert_id, attempts, title, body, created_at in pending:
            if alert_id in tried:
                continue
            if not_before is not None and created_at < not_before:
                continue
            tried.add(alert_id)
            mine = DeskAlertRecord.id == alert_id
            with self._db.sessions.begin() as session:
                # An overlapping tick that took this attempt first sends it instead.
                claimed = session.execute(
                    update(DeskAlertRecord)
                    .where(mine, DeskAlertRecord.attempts == attempts)
                    .values(attempts=attempts + 1)
                )
            if claimed.rowcount != 1:  # type: ignore[attr-defined]
                continue
            try:
                await sender.send(title, body)
            except AlertSuppressedError:
                # Retrying cannot help: the address is gone or changed.
                values: Detail = {"last_error": "suppressed", "attempts": MAX_ATTEMPTS}
            except Exception as error:
                values = {"last_error": type(error).__name__[:64]}
            else:
                values = {
                    "sent_at": self._db.now(),
                    "channel": sender.channel,
                    "last_error": None,
                }
            with self._db.sessions.begin() as session:
                session.execute(update(DeskAlertRecord).where(mine).values(**values))

    def list(self, day: date) -> list[Detail]:
        with self._db.sessions() as session:
            records = session.scalars(
                select(DeskAlertRecord)
                .where(DeskAlertRecord.trading_date == day)
                .order_by(DeskAlertRecord.id)
            )
            return [_alert(record) for record in records]
