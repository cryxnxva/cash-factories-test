from datetime import UTC, datetime, timedelta

import httpx
import pytest
import respx

from app.services.coingecko import fetch_daily_prices

MARKET_CHART_URL = "https://api.coingecko.com/api/v3/coins/bitcoin/market_chart"
QUERY_PARAMS = {"vs_currency": "usd", "days": 120}


def _ts_ms(days_ago: int) -> int:
    dt = datetime.now(tz=UTC) - timedelta(days=days_ago)
    return int(dt.timestamp() * 1000)


def _payload() -> dict:
    ts_closed_1, ts_closed_2, ts_partial = _ts_ms(2), _ts_ms(1), _ts_ms(0)
    return {
        "prices": [
            [ts_closed_1, 50000.5],
            [ts_closed_2, 51000.25],
            [ts_partial, 99999.0],
        ],
        "total_volumes": [
            [ts_closed_1, 1000000.0],
            [ts_closed_2, 1100000.0],
            [ts_partial, 1.0],
        ],
        "market_caps": [[ts_closed_1, 900000000000.0]],
    }


@respx.mock
def test_fetch_daily_prices_returns_only_closed_days():
    respx.get(MARKET_CHART_URL, params=QUERY_PARAMS).respond(json=_payload())

    points = fetch_daily_prices("bitcoin", 120)

    assert len(points) == 2  # partial candle for today is dropped
    assert points[0].price.as_tuple().exponent == -1  # Decimal(str(float)) keeps source digits
    assert str(points[0].price) == "50000.5"
    assert points[0].market_cap is not None
    assert points[1].market_cap is None  # cap missing for that timestamp
    assert [p.captured_at for p in points] == sorted(p.captured_at for p in points)


@respx.mock
def test_fetch_daily_prices_retries_on_5xx_then_succeeds():
    route = respx.get(MARKET_CHART_URL, params=QUERY_PARAMS)
    route.mock(side_effect=[
        httpx.Response(503),
        httpx.Response(500),
        httpx.Response(200, json=_payload()),
    ])

    points = fetch_daily_prices("bitcoin", 120)

    assert len(points) == 2
    assert route.call_count == 3


@respx.mock
def test_fetch_daily_prices_does_not_retry_client_errors():
    route = respx.get(MARKET_CHART_URL, params=QUERY_PARAMS).respond(status_code=404)

    with pytest.raises(httpx.HTTPStatusError):
        fetch_daily_prices("bitcoin", 120)

    assert route.call_count == 1


@respx.mock
def test_fetch_daily_prices_retries_are_bounded():
    route = respx.get(MARKET_CHART_URL, params=QUERY_PARAMS).respond(status_code=503)

    with pytest.raises(httpx.HTTPStatusError):
        fetch_daily_prices("bitcoin", 120)

    assert route.call_count == 3


@respx.mock
def test_fetch_daily_prices_retries_on_timeout_then_succeeds():
    route = respx.get(MARKET_CHART_URL, params=QUERY_PARAMS)
    route.mock(side_effect=[
        httpx.ConnectTimeout("boom"),
        httpx.ReadTimeout("boom"),
        httpx.Response(200, json=_payload()),
    ])

    points = fetch_daily_prices("bitcoin", 120)

    assert len(points) == 2
    assert route.call_count == 3


@respx.mock
def test_fetch_daily_prices_does_not_retry_rate_limit():
    route = respx.get(MARKET_CHART_URL, params=QUERY_PARAMS).respond(status_code=429)

    with pytest.raises(httpx.HTTPStatusError):
        fetch_daily_prices("bitcoin", 120)

    assert route.call_count == 1


@respx.mock
def test_fetch_daily_prices_rejects_days_below_daily_granularity():
    with pytest.raises(ValueError, match="days must be > 90"):
        fetch_daily_prices("bitcoin", 7)


@respx.mock
def test_fetch_daily_prices_rejects_unexpected_payload_shape():
    respx.get(MARKET_CHART_URL, params=QUERY_PARAMS).respond(json={"status": "ok"})

    with pytest.raises(ValueError, match="no 'prices' key"):
        fetch_daily_prices("bitcoin", 120)
