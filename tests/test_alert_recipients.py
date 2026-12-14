import asyncio

import httpx
import pytest

from portfolio_mcp.alert_recipients import (
    ClerkContactDirectory,
    VerifiedContact,
    confirmed_contact,
    mail_transport_from_environment,
    mask_address,
)
from portfolio_mcp.provider import ProviderConfigurationError

SUBJECT = "user_2abcDEF"


def clerk_user(status: str = "verified", primary: str = "idn_1") -> dict:
    return {
        "id": SUBJECT,
        "primary_email_address_id": primary,
        "email_addresses": [
            {
                "id": "idn_1",
                "email_address": "larry@example.com",
                "verification": {"status": status},
            },
            {
                "id": "idn_2",
                "email_address": "other@example.com",
                "verification": {"status": "verified"},
            },
        ],
    }


def directory(body: dict | None, status_code: int = 200, seen=None):
    def handle(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        return httpx.Response(status_code, json=body)

    return ClerkContactDirectory("sk_test_fake", httpx.MockTransport(handle))


def test_reads_the_verified_primary_address_server_side() -> None:
    seen: list[httpx.Request] = []

    contact = asyncio.run(directory(clerk_user(), seen=seen).primary_contact(SUBJECT))

    assert contact == VerifiedContact("idn_1", "larry@example.com")
    assert contact is not None
    assert contact.masked == "l***@example.com"
    assert seen[0].url.path == f"/v1/users/{SUBJECT}"
    assert seen[0].headers["authorization"] == "Bearer sk_test_fake"


@pytest.mark.parametrize(
    "body",
    [
        clerk_user(status="unverified"),
        clerk_user(primary="idn_missing"),
        {"email_addresses": "bad"},
    ],
)
def test_no_contact_without_a_verified_primary(body) -> None:
    assert asyncio.run(directory(body).primary_contact(SUBJECT)) is None


def test_unknown_or_malformed_subject_has_no_contact() -> None:
    seen: list[httpx.Request] = []

    assert asyncio.run(directory(None, 404).primary_contact(SUBJECT)) is None
    assert (
        asyncio.run(directory(clerk_user(), seen=seen).primary_contact("../users"))
        is None
    )
    assert seen == []


def test_lookup_outage_raises_instead_of_guessing() -> None:
    with pytest.raises(httpx.HTTPStatusError):
        asyncio.run(directory({}, 503).primary_contact(SUBJECT))


def test_delivery_requires_the_address_verified_at_opt_in() -> None:
    clerk = directory(clerk_user(primary="idn_2"))

    assert asyncio.run(confirmed_contact(clerk, SUBJECT, "idn_1")) is None
    assert asyncio.run(confirmed_contact(clerk, SUBJECT, None)) is None
    assert asyncio.run(confirmed_contact(clerk, SUBJECT, "idn_2")) == VerifiedContact(
        "idn_2", "other@example.com"
    )


def test_mask_address() -> None:
    assert mask_address("larry@example.com") == "l***@example.com"
    assert mask_address("nonsense") == "***"


def test_transport_never_reads_a_global_recipient() -> None:
    transport = mail_transport_from_environment(
        {
            "ALERT_SMTP_HOST": "smtp.example.com",
            "ALERT_SMTP_USERNAME": "desk@example.com",
            "ALERT_SMTP_PASSWORD": "fake",
            "ALERT_EMAIL_TO": "owner@example.com",
        }
    )

    assert transport is not None
    assert "owner@example.com" not in repr(vars(transport))
    assert mail_transport_from_environment({}) is None
    with pytest.raises(ProviderConfigurationError):
        mail_transport_from_environment({"ALERT_SMTP_HOST": "smtp.example.com"})
