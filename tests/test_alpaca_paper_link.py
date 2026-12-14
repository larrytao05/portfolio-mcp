import asyncio

import pytest

from portfolio_mcp.alpaca_paper_link import (
    PaperCredentialRejectedError,
    PaperLinkRateLimitedError,
    PaperLinkUnavailableError,
    parse_paper_credentials,
    validate_paper_credentials,
)
from portfolio_mcp.credential_crypto import PaperCredentials
from portfolio_mcp.provider import ProviderUnavailableError

API_SENTINEL = "PKSENTINELAPIKEY0001"
SECRET_SENTINEL = "SECRETSENTINELVALUE000000000000000000001"
ACTIVE = {
    "id": "8f1c2b3a-0000-4000-8000-000000000001",
    "status": "ACTIVE",
    "trading_blocked": False,
    "account_blocked": False,
    "currency": "USD",
}


class FakeClient:
    def __init__(self, status: int = 200, body: object = None, error=None):
        self.status = status
        self.body = ACTIVE if body is None else body
        self.error = error
        self.calls: list[tuple[str, dict[str, str]]] = []

    def request(self, url: str, headers: dict[str, str]) -> tuple[int, object]:
        self.calls.append((url, headers))
        if self.error:
            raise self.error
        return self.status, self.body


def _validate(client: FakeClient):
    return asyncio.run(
        validate_paper_credentials(
            PaperCredentials(API_SENTINEL, SECRET_SENTINEL), client
        )
    )


def test_validates_only_against_paper_account_endpoint() -> None:
    client = FakeClient()
    identity = _validate(client)
    assert identity.upstream_account_id == ACTIVE["id"]
    assert [url for url, _ in client.calls] == [
        "https://paper-api.alpaca.markets/v2/account"
    ]
    assert client.calls[0][1]["APCA-API-KEY-ID"] == API_SENTINEL


@pytest.mark.parametrize("status", [401, 403])
def test_unauthorized_or_live_keys_are_rejected_without_trying_live(
    status: int,
) -> None:
    client = FakeClient(status, {"message": SECRET_SENTINEL})
    with pytest.raises(PaperCredentialRejectedError) as error:
        _validate(client)
    assert len(client.calls) == 1
    assert SECRET_SENTINEL not in str(error.value)
    assert API_SENTINEL not in str(error.value)


@pytest.mark.parametrize(
    ("client", "expected"),
    [
        (FakeClient(429), PaperLinkRateLimitedError),
        (FakeClient(500), PaperLinkUnavailableError),
        (FakeClient(302), PaperLinkUnavailableError),
        (FakeClient(200, ["not", "a", "mapping"]), PaperLinkUnavailableError),
        (FakeClient(200, {**ACTIVE, "id": ""}), PaperLinkUnavailableError),
        (
            FakeClient(error=ProviderUnavailableError("timeout")),
            PaperLinkUnavailableError,
        ),
    ],
)
def test_outage_and_malformed_responses_are_unavailable(
    client: FakeClient, expected: type[Exception]
) -> None:
    with pytest.raises(expected):
        _validate(client)


@pytest.mark.parametrize(
    "change",
    [
        {"status": "ACCOUNT_CLOSED"},
        {"trading_blocked": True},
        {"account_blocked": True},
    ],
)
def test_inactive_or_blocked_accounts_are_rejected(change: dict[str, object]) -> None:
    with pytest.raises(PaperCredentialRejectedError):
        _validate(FakeClient(body={**ACTIVE, **change}))


@pytest.mark.parametrize(
    ("api_key", "secret_key"),
    [
        (None, SECRET_SENTINEL),
        (API_SENTINEL, 5),
        ("", SECRET_SENTINEL),
        ("short", SECRET_SENTINEL),
        (API_SENTINEL, "has space in it here"),
        (API_SENTINEL, "x" * 129),
    ],
)
def test_input_is_bounded_and_never_echoed(api_key: object, secret_key: object) -> None:
    with pytest.raises(PaperCredentialRejectedError) as error:
        parse_paper_credentials(api_key, secret_key)
    assert SECRET_SENTINEL not in str(error.value)


def test_parses_well_formed_keys() -> None:
    assert parse_paper_credentials(API_SENTINEL, SECRET_SENTINEL) == PaperCredentials(
        API_SENTINEL, SECRET_SENTINEL
    )
