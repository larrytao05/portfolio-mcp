"""Where a user's desk alerts go: their own verified email, looked up server side.

The deployment owns the mail transport; the recipient comes only from Clerk's
Backend API for the user's own subject. The desk stores the id of the address
that was verified at opt-in, never an address typed in a browser, and sends
nothing when that address is no longer the user's verified primary one.
"""

import asyncio
import os
import re
import smtplib
import ssl
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from email.message import EmailMessage
from typing import Protocol

import httpx

from portfolio_mcp.provider import ProviderConfigurationError

CLERK_API = "https://api.clerk.com/v1"
_TIMEOUT = 10
_SUBJECT = re.compile(r"user_[A-Za-z0-9]{1,64}")


@dataclass(frozen=True)
class VerifiedContact:
    reference: str
    address: str

    @property
    def masked(self) -> str:
        return mask_address(self.address)


def mask_address(address: str) -> str:
    local, _, domain = address.partition("@")
    return f"{local[:1]}***@{domain}" if local and domain else "***"


class ContactDirectory(Protocol):
    async def primary_contact(self, subject: str) -> VerifiedContact | None:
        """The subject's verified primary email, or None when there is none."""
        ...


class ClerkContactDirectory:
    def __init__(
        self,
        secret_key: str,
        transport: httpx.AsyncBaseTransport | None = None,
        base_url: str = CLERK_API,
    ) -> None:
        self._secret_key = secret_key
        self._transport = transport
        self._base_url = base_url

    async def primary_contact(self, subject: str) -> VerifiedContact | None:
        if not _SUBJECT.fullmatch(subject):
            return None
        async with httpx.AsyncClient(
            timeout=_TIMEOUT, transport=self._transport, follow_redirects=False
        ) as client:
            response = await client.get(
                f"{self._base_url}/users/{subject}",
                headers={"Authorization": f"Bearer {self._secret_key}"},
            )
        if response.status_code == 404:
            return None
        response.raise_for_status()
        return _primary(response.json())


def _primary(body: object) -> VerifiedContact | None:
    if not isinstance(body, Mapping):
        return None
    primary = body.get("primary_email_address_id")
    for item in body.get("email_addresses") or []:
        if not isinstance(item, Mapping) or item.get("id") != primary:
            continue
        verification = item.get("verification")
        address = item.get("email_address")
        if (
            isinstance(primary, str)
            and isinstance(address, str)
            and isinstance(verification, Mapping)
            and verification.get("status") == "verified"
        ):
            return VerifiedContact(primary, address)
    return None


async def confirmed_contact(
    directory: ContactDirectory, subject: str, reference: str | None
) -> VerifiedContact | None:
    """The contact to send to, only while it is still the one the user verified."""
    if not reference:
        return None
    contact = await directory.primary_contact(subject)
    return contact if contact is not None and contact.reference == reference else None


class MailTransport(Protocol):
    channel: str

    async def send(self, recipient: str, title: str, body: str) -> None: ...


class SmtpTransport:
    channel = "email"

    def __init__(
        self, host: str, port: int, username: str, password: str, sender: str
    ) -> None:
        self._host = host
        self._port = port
        self._username = username
        self._password = password
        self._sender = sender

    async def send(self, recipient: str, title: str, body: str) -> None:
        await asyncio.to_thread(self._send, recipient, title, body)

    def _send(self, recipient: str, title: str, body: str) -> None:
        message = EmailMessage()
        message["Subject"] = title
        message["From"] = self._sender
        message["To"] = recipient
        message.set_content(body)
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


def mail_transport_from_environment(
    environment: Mapping[str, str] | None = None,
) -> SmtpTransport | None:
    """The deployment's mail transport, or None. Half a configuration is an error.

    ALERT_EMAIL_TO is deliberately not read: recipients are per user.
    """
    source = os.environ if environment is None else environment
    names = ("ALERT_SMTP_HOST", "ALERT_SMTP_USERNAME", "ALERT_SMTP_PASSWORD")
    if not any(source.get(name) for name in names):
        return None
    missing = [name for name in names if not source.get(name)]
    if missing:
        raise ProviderConfigurationError(
            f"Missing required alert configuration: {', '.join(missing)}"
        )
    try:
        port = int(source.get("ALERT_SMTP_PORT") or 587)
    except ValueError as error:
        raise ProviderConfigurationError("ALERT_SMTP_PORT must be a number") from error
    return SmtpTransport(
        source["ALERT_SMTP_HOST"],
        port,
        source["ALERT_SMTP_USERNAME"],
        source["ALERT_SMTP_PASSWORD"],
        source.get("ALERT_EMAIL_FROM") or source["ALERT_SMTP_USERNAME"],
    )


def contact_directory_from_environment(
    environment: Mapping[str, str] | None = None,
) -> ClerkContactDirectory | None:
    source = os.environ if environment is None else environment
    secret = source.get("CLERK_SECRET_KEY")
    return ClerkContactDirectory(secret) if secret else None


class AlertSuppressedError(Exception):
    pass


class VerifiedEmailSender:
    """Sends to the user's verified primary address, only while it is unchanged."""

    channel = "email"

    def __init__(
        self,
        transport: MailTransport,
        directory: ContactDirectory,
        subject: str,
        reference: str,
        not_before: datetime | None = None,
    ) -> None:
        self._transport = transport
        self._directory = directory
        self._subject = subject
        self._reference = reference
        self.not_before = not_before

    async def send(self, title: str, body: str) -> None:
        contact = await confirmed_contact(
            self._directory, self._subject, self._reference
        )
        if contact is None:
            raise AlertSuppressedError("The verified alert address is not current")
        await self._transport.send(contact.address, title, body)
