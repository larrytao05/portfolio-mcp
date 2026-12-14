import os
from dataclasses import dataclass, field
from typing import Mapping, Self

from portfolio_mcp.provider import ProviderConfigurationError

DEFAULT_SCHWAB_CALLBACK_URL = "https://127.0.0.1:8182"
ALPACA_PAPER_URL = "https://paper-api.alpaca.markets"
ALPACA_LIVE_URL = "https://api.alpaca.markets"


@dataclass(frozen=True)
class SnapTradeSettings:
    client_id: str
    consumer_key: str

    @classmethod
    def from_environment(
        cls, environment: Mapping[str, str] | None = None
    ) -> "SnapTradeSettings":
        source = os.environ if environment is None else environment
        required = ("SNAPTRADE_CLIENT_ID", "SNAPTRADE_CONSUMER_KEY")
        missing = [name for name in required if not source.get(name)]
        if missing:
            names = ", ".join(missing)
            raise ProviderConfigurationError(
                f"Missing required SnapTrade configuration: {names}"
            )

        return cls(
            client_id=source["SNAPTRADE_CLIENT_ID"],
            consumer_key=source["SNAPTRADE_CONSUMER_KEY"],
        )


@dataclass(frozen=True)
class SchwabSettings:
    client_id: str
    client_secret: str
    refresh_token: str
    callback_url: str = DEFAULT_SCHWAB_CALLBACK_URL

    @classmethod
    def from_environment(cls, environment: Mapping[str, str] | None = None) -> Self:
        source = os.environ if environment is None else environment
        required = (
            "SCHWAB_CLIENT_ID",
            "SCHWAB_CLIENT_SECRET",
            "SCHWAB_REFRESH_TOKEN",
        )
        missing = [name for name in required if not source.get(name)]
        if missing:
            raise ProviderConfigurationError(
                f"Missing required Schwab configuration: {', '.join(missing)}"
            )

        return cls(
            client_id=source["SCHWAB_CLIENT_ID"],
            client_secret=source["SCHWAB_CLIENT_SECRET"],
            refresh_token=source["SCHWAB_REFRESH_TOKEN"],
            callback_url=source.get("SCHWAB_CALLBACK_URL", DEFAULT_SCHWAB_CALLBACK_URL),
        )


@dataclass(frozen=True)
class ExecutionSettings:
    provider: str = "fixture"
    schwab_execution_enabled: bool = False

    @property
    def permits_schwab_execution(self) -> bool:
        return self.provider == "schwab" and self.schwab_execution_enabled

    @classmethod
    def from_environment(
        cls, environment: Mapping[str, str] | None = None
    ) -> "ExecutionSettings":
        source = os.environ if environment is None else environment
        provider = source.get("EXECUTION_PROVIDER", "fixture").lower().strip()
        if provider not in ("fixture", "schwab"):
            raise ProviderConfigurationError(
                "EXECUTION_PROVIDER must be either 'fixture' or 'schwab'"
            )
        opt_in_raw = source.get("SCHWAB_EXECUTION_ENABLED", "").lower().strip()
        schwab_execution_enabled = opt_in_raw in ("true", "1", "yes")
        if source.get("VERCEL") and schwab_execution_enabled:
            raise ProviderConfigurationError(
                "Hosted deployments use Alpaca paper trading only"
            )
        return cls(
            provider=provider,
            schwab_execution_enabled=schwab_execution_enabled,
        )


@dataclass(frozen=True)
class AlpacaMarketDataSettings:
    api_key: str = field(repr=False)
    secret_key: str = field(repr=False)
    trading_base_url: str = ALPACA_PAPER_URL
    allow_live: bool = False

    def __post_init__(self) -> None:
        if self.trading_base_url not in {ALPACA_PAPER_URL, ALPACA_LIVE_URL}:
            raise ProviderConfigurationError("Invalid ALPACA_TRADING_BASE_URL")
        if self.trading_base_url == ALPACA_LIVE_URL and not self.allow_live:
            raise ProviderConfigurationError(
                "Live Alpaca requires ALPACA_ALLOW_LIVE=true"
            )

    @property
    def trading_environment(self) -> str:
        return "paper" if self.trading_base_url == ALPACA_PAPER_URL else "live"

    @classmethod
    def from_environment(
        cls, environment: Mapping[str, str] | None = None
    ) -> "AlpacaMarketDataSettings":
        source = os.environ if environment is None else environment
        base_url = source.get("ALPACA_TRADING_BASE_URL", ALPACA_PAPER_URL).rstrip("/")
        allow_live = source.get("ALPACA_ALLOW_LIVE", "").lower() == "true"
        if source.get("VERCEL") and base_url != ALPACA_PAPER_URL:
            raise ProviderConfigurationError(
                "Hosted deployments use Alpaca paper trading only"
            )
        key, secret = (
            ("ALPACA_PAPER_API_KEY", "ALPACA_PAPER_SECRET_KEY")
            if base_url == ALPACA_PAPER_URL
            else ("ALPACA_API_KEY", "ALPACA_SECRET_KEY")
        )
        settings = cls(
            source.get(key, ""), source.get(secret, ""), base_url, allow_live
        )
        missing = [name for name in (key, secret) if not source.get(name)]
        if missing:
            raise ProviderConfigurationError(
                f"Missing required Alpaca configuration: {', '.join(missing)}"
            )
        return settings
