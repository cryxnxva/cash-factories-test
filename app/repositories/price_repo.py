from collections.abc import Sequence
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.dto import PricePoint
from app.models.price_history import PriceHistory
from app.repositories.common import insert_ignore


def upsert_prices(
    session: Session, coin_id: int, source_id: int, points: Sequence[PricePoint]
) -> int:
    """Store daily candles idempotently; returns count of newly inserted rows.

    Single-source assumption: reads below filter by coin only, which is exact
    while CoinGecko is the only price source; revisit if a second one lands.
    """
    if not points:
        return 0
    values = [
        {
            "coin_id": coin_id,
            "source_id": source_id,
            "captured_at": point.captured_at,
            "price": point.price,
            "volume_24h": point.volume_24h,
            "market_cap": point.market_cap,
        }
        for point in points
    ]
    return insert_ignore(session, PriceHistory.__table__, values)


def get_history(session: Session, coin_id: int) -> list[PriceHistory]:
    """Full candle series for a coin, oldest first (backfill/backtest input)."""
    return list(
        session.scalars(
            select(PriceHistory)
            .where(PriceHistory.coin_id == coin_id)
            .order_by(PriceHistory.captured_at.asc())
        ).all()
    )


def get_last_n(session: Session, coin_id: int, n: int) -> list[PriceHistory]:
    """Last n closed candles for a coin, oldest first (model input order)."""
    if n <= 0:
        return []
    rows = session.scalars(
        select(PriceHistory)
        .where(PriceHistory.coin_id == coin_id)
        .order_by(PriceHistory.captured_at.desc())
        .limit(n)
    ).all()
    return list(reversed(rows))


def get_price_for_date(session: Session, coin_id: int, day: date) -> PriceHistory | None:
    return session.scalar(
        select(PriceHistory).where(
            PriceHistory.coin_id == coin_id,
            PriceHistory.captured_at == day,
        )
    )


def get_recent_prices(session: Session, coin_id: int, days: int) -> list[PriceHistory]:
    """The `days` most recent candles, oldest first (chart data).

    Deterministic count: min(days, stored) rows even when the series has gaps.
    """
    if days <= 0:
        return []
    rows = session.scalars(
        select(PriceHistory)
        .where(PriceHistory.coin_id == coin_id)
        .order_by(PriceHistory.captured_at.desc())
        .limit(days)
    ).all()
    return list(reversed(rows))


def get_last_date(session: Session, coin_id: int) -> date | None:
    """Newest stored candle day - feeds the data-freshness risk trigger."""
    return session.scalar(
        select(PriceHistory.captured_at)
        .where(PriceHistory.coin_id == coin_id)
        .order_by(PriceHistory.captured_at.desc())
        .limit(1)
    )
