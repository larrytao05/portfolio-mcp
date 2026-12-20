import asyncio

import pytest

from portfolio_mcp.alert_recipients import (
    VerifiedContact,
    confirmed_contact,
    mail_transport_from_environment,
    mask_address,
)
from portfolio_mcp.provider import ProviderConfigurationError

SUBJECT = "100000000000000000001"


class Directory:
    def __init__(self, contact: VerifiedContact | None) -> None:
        self._contact = contact

    async def primary_contact(self, subject: str) -> VerifiedContact | None:
        return self._contact if subject == SUBJECT else None


def test_delivery_requires_the_address_verified_at_opt_in() -> None:
    current = VerifiedContact("idn_2", "other@example.com")
    directory = Directory(current)

    assert asyncio.run(confirmed_contact(directory, SUBJECT, "idn_1")) is None
    assert asyncio.run(confirmed_contact(directory, SUBJECT, None)) is None
    assert asyncio.run(confirmed_contact(directory, SUBJECT, "idn_2")) == current
    assert current.masked == "o***@example.com"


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
