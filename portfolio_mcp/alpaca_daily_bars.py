from collections.abc import Callable, Sequence
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from urllib.parse import urlencode

from portfolio_mcp.alpaca_market_data import (
    NY,
    AlpacaHttpClient,
    UrllibAlpacaHttpClient,
    mapping,
    number,
    text,
    timestamp,
)
from portfolio_mcp.config import AlpacaMarketDataSettings
from portfolio_mcp.price_store import DailyBar
from portfolio_mcp.provider import (
    ProviderAuthenticationError,
    ProviderAuthorizationError,
    ProviderRateLimitError,
    ProviderResponseError,
    ProviderUnavailableError,
)

BARS_URL = "https://data.alpaca.markets/v2/stocks/bars"


class AlpacaDailyBarProvider:
    source = "alpaca_sip_daily"

    def __init__(
        self,
        settings: AlpacaMarketDataSettings,
        *,
        http_client: AlpacaHttpClient | None = None,
        clock: Callable[[], datetime] | None = None,
    ):
        self._client = http_client or UrllibAlpacaHttpClient()
        self._headers = {
            "APCA-API-KEY-ID": settings.api_key,
            "APCA-API-SECRET-KEY": settings.secret_key,
            "Accept": "application/json",
        }
        self._clock = clock or (lambda: datetime.now(UTC))

    def get_daily_bars(
        self, symbols: Sequence[str], start: date, end: date
    ) -> dict[str, list[DailyBar]]:
        # Only completed sessions: the free SIP feed excludes the latest 15 minutes.
        end = min(end, self._clock().astimezone(NY).date() - timedelta(days=1))
        if not symbols or start > end:
            return {}
        raw = self._fetch(symbols, start, end, "raw")
        adjusted = self._fetch(symbols, start, end, "all")
        result: dict[str, list[DailyBar]] = {}
        for symbol, rows in raw.items():
            closes = {day: values[3] for day, values in adjusted.get(symbol, [])}
            if set(closes) != {day for day, _ in rows}:
                raise ProviderResponseError(
                    "Alpaca returned mismatched raw and adjusted bars"
                )
            result[symbol] = [
                DailyBar(
                    symbol,
                    day,
                    values[0],
                    values[1],
                    values[2],
                    values[3],
                    int(values[4]),
                    closes[day],
                    self.source,
                )
                for day, values in rows
            ]
        if set(adjusted) - set(raw):
            raise ProviderResponseError(
                "Alpaca returned mismatched raw and adjusted bars"
            )
        return result

    def _fetch(
        self, symbols: Sequence[str], start: date, end: date, adjustment: str
    ) -> dict[str, list[tuple[date, list[Decimal]]]]:
        params = {
            "symbols": ",".join(symbols),
            "timeframe": "1Day",
            "start": start.isoformat(),
            "end": end.isoformat(),
            "adjustment": adjustment,
            "feed": "sip",
            "limit": "10000",
            "sort": "asc",
        }
        result: dict[str, list[tuple[date, list[Decimal]]]] = {}
        tokens: set[str] = set()
        while True:
            body = mapping(self._get(f"{BARS_URL}?{urlencode(params)}"))
            for symbol, items in mapping(body.get("bars") or {}).items():
                if symbol not in symbols or not isinstance(items, list):
                    raise ProviderResponseError("Alpaca returned invalid bars")
                rows = result.setdefault(symbol, [])
                for item in items:
                    row = mapping(item)
                    day = timestamp(row.get("t")).astimezone(NY).date()
                    values = [number(row.get(key)) for key in ("o", "h", "l", "c", "v")]
                    if (
                        not start <= day <= end
                        or (rows and day <= rows[-1][0])
                        or any(value <= 0 for value in values[:4])
                        or values[4] < 0
                        or (adjustment == "raw" and values[4] % 1)
                        or values[1] < max(values[0], values[2], values[3])
                        or values[2] > min(values[0], values[3])
                    ):
                        raise ProviderResponseError("Alpaca returned invalid bars")
                    rows.append((day, values))
            token = body.get("next_page_token")
            if not token:
                return result
            token = text(token)
            if token in tokens:
                raise ProviderResponseError("Alpaca returned repeated pagination")
            tokens.add(token)
            params["page_token"] = token

    def _get(self, url: str) -> object:
        status, body = self._client.request(url, self._headers)
        if status == 401:
            raise ProviderAuthenticationError("Unable to authenticate with Alpaca")
        if status == 403:
            raise ProviderAuthorizationError("Alpaca feed access is not authorized")
        if status == 429:
            raise ProviderRateLimitError("Alpaca rate limit reached; try again later")
        if status >= 500:
            raise ProviderUnavailableError("Alpaca market data is unavailable")
        if status != 200:
            raise ProviderResponseError("Alpaca returned an invalid response")
        return body
