import asyncio
import re
from collections.abc import Mapping
from dataclasses import dataclass

from portfolio_mcp.alpaca_market_data import AlpacaHttpClient, UrllibAlpacaHttpClient
from portfolio_mcp.config import ALPACA_PAPER_URL
from portfolio_mcp.credential_crypto import PaperCredentials
from portfolio_mcp.provider import ProviderError

_KEY_PATTERN = re.compile(r"[\x21-\x7e]{8,128}")
_ACCOUNT_ID_PATTERN = re.compile(r"[A-Za-z0-9-]{8,64}")


class PaperCredentialRejectedError(ValueError):
    pass


class PaperLinkUnavailableError(ValueError):
    pass


class PaperLinkRateLimitedError(PaperLinkUnavailableError):
    pass


@dataclass(frozen=True)
class PaperAccountIdentity:
    upstream_account_id: str
    currency: str


def parse_paper_credentials(api_key: object, secret_key: object) -> PaperCredentials:
    if not isinstance(api_key, str) or not isinstance(secret_key, str):
        raise PaperCredentialRejectedError("Enter an Alpaca paper API key and secret")
    if not _KEY_PATTERN.fullmatch(api_key) or not _KEY_PATTERN.fullmatch(secret_key):
        raise PaperCredentialRejectedError("Enter an Alpaca paper API key and secret")
    return PaperCredentials(api_key, secret_key)


def _identity(body: object) -> PaperAccountIdentity:
    if not isinstance(body, Mapping):
        raise PaperLinkUnavailableError("Alpaca returned an unexpected response")
    account_id = body.get("id")
    if not isinstance(account_id, str) or not _ACCOUNT_ID_PATTERN.fullmatch(account_id):
        raise PaperLinkUnavailableError("Alpaca returned an unexpected response")
    if (
        body.get("status") != "ACTIVE"
        or body.get("trading_blocked") is not False
        or body.get("account_blocked") is not False
    ):
        raise PaperCredentialRejectedError(
            "This Alpaca paper account is not active for trading"
        )
    currency = body.get("currency")
    return PaperAccountIdentity(
        account_id, currency if isinstance(currency, str) else "USD"
    )


async def validate_paper_credentials(
    credentials: PaperCredentials, http_client: AlpacaHttpClient | None = None
) -> PaperAccountIdentity:
    client = http_client or UrllibAlpacaHttpClient()
    headers = {
        "APCA-API-KEY-ID": credentials.api_key,
        "APCA-API-SECRET-KEY": credentials.secret_key,
        "Accept": "application/json",
    }
    try:
        status, body = await asyncio.to_thread(
            client.request, f"{ALPACA_PAPER_URL}/v2/account", headers
        )
    except ProviderError:
        raise PaperLinkUnavailableError("Alpaca is unavailable; try again") from None
    if status in (401, 403):
        raise PaperCredentialRejectedError(
            "Alpaca rejected these keys; use keys from your paper account"
        )
    if status == 429:
        raise PaperLinkRateLimitedError("Alpaca rate limit reached; try again later")
    if status != 200:
        raise PaperLinkUnavailableError("Alpaca is unavailable; try again")
    return _identity(body)
