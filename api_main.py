import os

import uvicorn
from fastapi import FastAPI

from portfolio_mcp.alert_recipients import (
    contact_directory_from_environment,
    mail_transport_from_environment,
)
from portfolio_mcp.alpaca_daily_bars import AlpacaDailyBarProvider
from portfolio_mcp.api import create_app
from portfolio_mcp.auth import (
    AuthConfigurationError,
    ClerkSettings,
    ClerkVerifier,
    create_unavailable_app,
)
from portfolio_mcp.bootstrap import (
    create_dashboard_providers,
    create_database_url,
    create_market_data_provider,
)
from portfolio_mcp.config import AlpacaMarketDataSettings
from portfolio_mcp.database import SchemaNotReadyError
from portfolio_mcp.desk_alerts import alert_sender_from_environment
from portfolio_mcp.owner_login import OwnerLogin
from portfolio_mcp.provider import ProviderConfigurationError
from portfolio_mcp.provider_registry import UnavailablePortfolioProvider

providers = create_dashboard_providers()
try:
    market_data = create_market_data_provider()
except ProviderConfigurationError:
    from portfolio_mcp.provider_registry import UnavailableMarketDataProvider

    market_data = UnavailableMarketDataProvider()

try:
    daily_bars = AlpacaDailyBarProvider(AlpacaMarketDataSettings.from_environment())
except ProviderConfigurationError:
    daily_bars = None


def build_app() -> FastAPI:
    try:
        clerk_settings = ClerkSettings.from_environment()
        return create_app(
            providers.get("fixture")
            or providers.get("snaptrade")
            or UnavailablePortfolioProvider(),
            market_data_provider=market_data,
            configured_providers=providers,
            database_url=create_database_url(),
            owner_login=OwnerLogin.from_environment(),
            owner_token=os.environ.get("PORTFOLIO_OWNER_TOKEN") or None,
            daily_bar_provider=daily_bars,
            cron_secret=os.environ.get("CRON_SECRET") or None,
            alert_sender=alert_sender_from_environment(),
            contact_directory=contact_directory_from_environment(),
            mail_transport=mail_transport_from_environment(),
            clerk=ClerkVerifier(clerk_settings) if clerk_settings else None,
            fixture_identity=os.environ.get("PORTFOLIO_FIXTURE_IDENTITY") == "1",
        )
    except SchemaNotReadyError:
        return create_unavailable_app(
            "schema_not_ready", "The database schema is not at the expected version"
        )
    except AuthConfigurationError:
        return create_unavailable_app(
            "auth_not_configured", "Sign-in is not configured; the API is closed"
        )


app = build_app()

if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=8000)
