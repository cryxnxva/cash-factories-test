from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import Date, DateTime, ForeignKey, Numeric, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class PriceHistory(Base):
    """Daily OHLC-free price point for a coin from one source.

    The UNIQUE constraint is what makes collector jobs idempotent: re-running a
    fetch for an already stored day is a no-op via ON CONFLICT DO NOTHING.
    """

    __tablename__ = "price_history"
    __table_args__ = (
        UniqueConstraint("coin_id", "source_id", "captured_at", name="uq_price_day_source"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    coin_id: Mapped[int] = mapped_column(ForeignKey("coins.id"))
    source_id: Mapped[int] = mapped_column(ForeignKey("sources.id"))
    captured_at: Mapped[date] = mapped_column(Date)  # candle day, no time component
    price: Mapped[Decimal] = mapped_column(Numeric(20, 8))
    volume_24h: Mapped[Decimal] = mapped_column(Numeric(30, 8))
    # Nullable: CoinGecko market_caps can be sparse/absent for some coins and
    # dates; storing fake zeros would break the "numbers must reconcile" rule
    market_cap: Mapped[Decimal | None] = mapped_column(Numeric(30, 8))
    fetched_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
