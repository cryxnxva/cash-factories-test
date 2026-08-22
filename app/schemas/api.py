"""Pydantic schemas for the JSON API. SQLAlchemy models never leave repos -
everything crossing the HTTP boundary is validated and documented here."""

from datetime import date, datetime
from typing import Any

from pydantic import BaseModel, ConfigDict


def _schema_extra(example: dict) -> dict:
    return {"json_schema_extra": {"examples": [example]}}


class CoinOut(BaseModel):
    id: int
    symbol: str
    name: str

    model_config = ConfigDict(
        json_schema_extra=_schema_extra({"id": 1, "symbol": "BTC", "name": "BTC"})
    )


class CoinWithPrice(CoinOut):
    last_price: float | None
    last_captured_at: date | None
    latest_direction: str | None
    latest_confidence: float | None

    model_config = ConfigDict(
        json_schema_extra=_schema_extra({
            "id": 1,
            "symbol": "BTC",
            "name": "BTC",
            "last_price": 61234.56,
            "last_captured_at": "2026-08-21",
            "latest_direction": "up",
            "latest_confidence": 0.8,
        })
    )


class PricePointOut(BaseModel):
    captured_at: date
    price: float
    volume_24h: float
    market_cap: float | None

    model_config = ConfigDict(
        json_schema_extra=_schema_extra({
            "captured_at": "2026-08-21",
            "price": 61234.56789,
            "volume_24h": 28123456789.0,
            "market_cap": None,
        })
    )


class PredictionOut(BaseModel):
    id: int
    coin_symbol: str
    created_at: datetime
    target_date: date
    horizon_days: int
    predicted_price: float
    interval_low: float
    interval_high: float
    confidence: float
    direction: str
    sentiment_adjustment: float
    risk_level: str
    risk_reason: str
    factors: dict[str, Any]
    summary: str | None
    status: str
    actual_price: float | None

    model_config = ConfigDict(
        json_schema_extra=_schema_extra({
            "id": 42,
            "coin_symbol": "BTC",
            "created_at": "2026-08-21T00:10:00Z",
            "target_date": "2026-08-28",
            "horizon_days": 7,
            "predicted_price": 61900.0,
            "interval_low": 60250.0,
            "interval_high": 63550.0,
            "confidence": 0.8,
            "direction": "up",
            "sentiment_adjustment": 0.00075,
            "risk_level": "MEDIUM",
            "risk_reason": "волатильность 30д 4.4% > 4%",
            "factors": {"models": [], "ensemble_price": 61800.0},
            "summary": "Ансамбль из трёх моделей прогнозирует ...",
            "status": "pending",
            "actual_price": None,
        })
    )


class AccuracyRowOut(BaseModel):
    model_name: str
    coin_symbol: str | None  # None = aggregated over all coins
    mae: float
    rmse: float
    mape: float
    interval_hit_rate: float
    sample_size: int
    calculated_at: datetime

    model_config = ConfigDict(
        json_schema_extra=_schema_extra({
            "model_name": "ensemble",
            "coin_symbol": None,
            "mae": 512.3,
            "rmse": 704.9,
            "mape": 1.8,
            "interval_hit_rate": 0.83,
            "sample_size": 90,
            "calculated_at": "2026-08-21T01:10:00Z",
        })
    )


class NewsOut(BaseModel):
    title: str
    url: str
    published_at: datetime
    sentiment_score: float

    model_config = ConfigDict(
        json_schema_extra=_schema_extra({
            "title": "Bitcoin surges past resistance on ETF inflows",
            "url": "https://example.com/btc-1",
            "published_at": "2026-08-21T09:30:00Z",
            "sentiment_score": 0.47,
        })
    )
