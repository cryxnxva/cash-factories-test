"""CoinGecko public API client - the only module allowed to call it.

Free-tier note: explicit interval=daily is plan-restricted, but days > 90
yields daily granularity automatically, which is what every caller needs.
"""

from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal

import httpx
from loguru import logger
from tenacity import RetryCallState, retry, retry_if_exception, stop_after_attempt, wait_exponential

from app.config import get_settings


@dataclass(frozen=True, slots=True)
class PricePoint:
    """One closed daily candle."""

    captured_at: date
    price: Decimal
    volume_24h: Decimal
    market_cap: Decimal | None


def _is_retryable(exc: BaseException) -> bool:
    # transport errors cover connect/read timeouts; 4xx are permanent by nature,
    # 429 is not retried per plan (rate-limit budget is spent on backoff instead)
    if isinstance(exc, httpx.TransportError):
        return True
    return isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code >= 500


def _log_retry(state: RetryCallState) -> None:
    logger.warning(
        "coingecko attempt {} failed: {}",
        state.attempt_number,
        state.outcome.exception() if state.outcome else "unknown",
    )


@retry(
    retry=retry_if_exception(_is_retryable),
    stop=stop_after_attempt(3),
    wait=wait_exponential(multiplier=1, min=1, max=8),
    before_sleep=_log_retry,
    reraise=True,
)
def _get_market_chart(coingecko_id: str, days: int) -> dict:
    settings = get_settings()
    url = f"{settings.coingecko_base_url}/coins/{coingecko_id}/market_chart"
    response = httpx.get(
        url,
        params={"vs_currency": "usd", "days": days},
        timeout=30.0,
        headers={"User-Agent": "FutureOracle/0.1"},
    )
    response.raise_for_status()
    return response.json()


def _to_decimal(value: float) -> Decimal:
    return Decimal(str(value))


def _to_day(ts_ms: float) -> date:
    return datetime.fromtimestamp(ts_ms / 1000, tz=UTC).date()


def fetch_daily_prices(coingecko_id: str, days: int = 120) -> list[PricePoint]:
    """Daily candles for one coin, oldest first, closed days only.

    The trailing point of market_chart is the running (incomplete) candle for
    today; storing it would freeze a partial price forever under ON CONFLICT
    DO NOTHING, so it is dropped here.
    """
    if days < 91:
        raise ValueError(
            "days must be > 90: CoinGecko auto-granularity is hourly below 91 days, "
            "which would corrupt daily closes"
        )
    payload = _get_market_chart(coingecko_id, days)

    prices = payload.get("prices")
    if prices is None:
        raise ValueError(f"unexpected CoinGecko payload for {coingecko_id!r}: no 'prices' key")

    volumes = {ts: vol for ts, vol in payload.get("total_volumes") or []}
    caps = {ts: cap for ts, cap in payload.get("market_caps") or []}

    points_by_day: dict[date, PricePoint] = {}
    today = datetime.now(tz=UTC).date()
    for ts_ms, price in prices:
        day = _to_day(ts_ms)
        if day >= today:
            continue
        volume = volumes.get(ts_ms)
        if volume is None:
            logger.warning("coingecko: no volume for {} at {}, skipping day", coingecko_id, day)
            continue
        cap = caps.get(ts_ms)
        points_by_day[day] = PricePoint(
            captured_at=day,
            price=_to_decimal(price),
            volume_24h=_to_decimal(volume),
            market_cap=_to_decimal(cap) if cap is not None else None,
        )

    return [points_by_day[day] for day in sorted(points_by_day)]
