from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal


@dataclass(frozen=True, slots=True)
class PricePoint:
    """One closed daily candle as delivered by a price source."""

    captured_at: date
    price: Decimal
    volume_24h: Decimal
    market_cap: Decimal | None


@dataclass(frozen=True, slots=True)
class RawNewsItem:
    """Feed entry before sentiment scoring."""

    title: str
    url: str
    published_at: datetime


@dataclass(frozen=True, slots=True)
class ScoredNews(RawNewsItem):
    """Feed entry with its lexicon sentiment attached by the service layer."""

    sentiment_score: float
