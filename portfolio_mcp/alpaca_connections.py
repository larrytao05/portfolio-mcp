from collections.abc import Callable
from typing import Protocol

from portfolio_mcp.alpaca_portfolio import AlpacaPortfolioProvider
from portfolio_mcp.config import ALPACA_PAPER_URL, AlpacaMarketDataSettings
from portfolio_mcp.connection_store import (
    ENCRYPTED,
    PAPER,
    AccountRoute,
    ConnectionStore,
)
from portfolio_mcp.credential_crypto import (
    CredentialBinding,
    CredentialCipher,
    CredentialUnavailableError,
    PaperCredentials,
)
from portfolio_mcp.provider import ProviderUnavailableError

PaperProviderFactory = Callable[[PaperCredentials], AlpacaPortfolioProvider]


class PaperProviders(Protocol):
    def provider(self, route: AccountRoute) -> AlpacaPortfolioProvider: ...


def paper_provider(credentials: PaperCredentials) -> AlpacaPortfolioProvider:
    return AlpacaPortfolioProvider(
        AlpacaMarketDataSettings(
            credentials.api_key, credentials.secret_key, ALPACA_PAPER_URL
        )
    )


def credential_binding(
    user_id: str, connection_id: str, upstream_account_id: str
) -> CredentialBinding:
    return CredentialBinding(
        user_id, connection_id, "alpaca", PAPER, upstream_account_id
    )


class PaperConnectionResolver:
    """Builds one user's Alpaca paper clients from their own stored keys."""

    def __init__(
        self,
        connections: ConnectionStore,
        user_id: str,
        cipher: CredentialCipher | None,
        factory: PaperProviderFactory = paper_provider,
    ) -> None:
        self._connections = connections
        self._user_id = user_id
        self._cipher = cipher
        self._factory = factory
        self._clients: dict[tuple[str, str, int], AlpacaPortfolioProvider] = {}

    def provider(self, route: AccountRoute) -> AlpacaPortfolioProvider:
        if (
            self._cipher is None
            or route.provider_route != "alpaca"
            or route.credential_reference != ENCRYPTED
            or route.environment != PAPER
            or not route.active
        ):
            raise ProviderUnavailableError("Alpaca connection requires relinking")
        key = (self._user_id, route.connection_id, route.credential_version)
        client = self._clients.get(key)
        if client is not None:
            return client
        stored = self._connections.credential(route.connection_id)
        if (
            stored is None
            or stored.credential_version != route.credential_version
            or stored.upstream_account_id != route.upstream_account_id
        ):
            raise ProviderUnavailableError("Alpaca connection requires relinking")
        binding = credential_binding(
            self._user_id, route.connection_id, route.upstream_account_id
        )
        try:
            credentials = self._cipher.decrypt(binding, stored.encrypted)
            if self._cipher.needs_rotation(stored.encrypted):
                self._connections.rotate_credential(
                    route.connection_id,
                    stored.credential_version,
                    self._cipher.reencrypt(binding, stored.encrypted),
                )
        except CredentialUnavailableError:
            raise ProviderUnavailableError(
                "Alpaca connection requires relinking"
            ) from None
        client = self._factory(credentials)
        if client.trading_environment != PAPER:
            raise ProviderUnavailableError("Alpaca connection requires relinking")
        self._clients[key] = client
        return client

    def require_current(self, route: AccountRoute) -> None:
        current = self._connections.account_route(route.account_id)
        if (
            current is None
            or not current.active
            or current.connection_id != route.connection_id
            or current.credential_version != route.credential_version
        ):
            raise ProviderUnavailableError("Account connection changed; try again")
