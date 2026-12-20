import os

import uvicorn
from fastapi import FastAPI

from portfolio_mcp.alert_recipients import mail_transport_from_environment
from portfolio_mcp.alpaca_daily_bars import AlpacaDailyBarProvider
from portfolio_mcp.api import create_app
from portfolio_mcp.auth import (
    AuthConfigurationError,
    create_owner_verification_app,
    create_unavailable_app,
)
from portfolio_mcp.bootstrap import (
    create_dashboard_providers,
    create_database_url,
    create_market_calendar,
    create_market_data_provider,
)
from portfolio_mcp.config import AlpacaMarketDataSettings
from portfolio_mcp.database import (
    Database,
    SchemaNotReadyError,
    at_revision,
    resolve_database_url,
)
from portfolio_mcp.desk_alerts import alert_sender_from_environment
from portfolio_mcp.google_sign_in import GoogleSettings, GoogleSignIn
from portfolio_mcp.provider import ProviderConfigurationError
from portfolio_mcp.provider_registry import UnavailablePortfolioProvider
from portfolio_mcp.users import USERS_REVISION, UserStore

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


def owner_verification_app(google: GoogleSettings | None) -> FastAPI | None:
    """Lets the owner prove their sign-in while existing data awaits ownership."""
    url = resolve_database_url(create_database_url())
    if google is None or not at_revision(url, USERS_REVISION):
        return None
    database = Database(url, auto_upgrade=False, require_head=False)
    return create_owner_verification_app(UserStore(database), GoogleSignIn(google))


def build_app() -> FastAPI:
    try:
        google = GoogleSettings.from_environment()
    except AuthConfigurationError:
        return create_unavailable_app(
            "auth_not_configured", "Sign-in is not configured; the API is closed"
        )
    try:
        return create_app(
            providers.get("fixture")
            or providers.get("snaptrade")
            or UnavailablePortfolioProvider(),
            market_data_provider=market_data,
            market_calendar=create_market_calendar(market_data),
            configured_providers=providers,
            database_url=create_database_url(),
            daily_bar_provider=daily_bars,
            cron_secret=os.environ.get("CRON_SECRET") or None,
            alert_sender=alert_sender_from_environment(),
            mail_transport=mail_transport_from_environment(),
            google=GoogleSignIn(google) if google else None,
            fixture_identity=os.environ.get("PORTFOLIO_FIXTURE_IDENTITY") == "1",
        )
    except SchemaNotReadyError:
        return owner_verification_app(google) or create_unavailable_app(
            "schema_not_ready", "The database schema is not at the expected version"
        )
    except AuthConfigurationError:
        return create_unavailable_app(
            "auth_not_configured", "Sign-in is not configured; the API is closed"
        )


app = build_app()

if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=8000)
