from datetime import datetime

from sqlalchemy import DateTime, Float, ForeignKey, String, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class AccuracyMetric(Base):
    """Backtest/evaluation quality metrics for one model on one coin.

    coin_id IS NULL means the metric aggregates all coins. Upserts must match
    the NULL case explicitly - SQL UNIQUE treats NULLs as distinct values.
    """

    __tablename__ = "accuracy_metrics"
    __table_args__ = (
        UniqueConstraint("model_name", "coin_id", name="uq_accuracy_model_coin"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    model_name: Mapped[str] = mapped_column(String(50))  # 'sma' | 'linreg' | 'ema' | 'ensemble'
    coin_id: Mapped[int | None] = mapped_column(ForeignKey("coins.id"))
    mae: Mapped[float] = mapped_column(Float)
    rmse: Mapped[float] = mapped_column(Float)
    mape: Mapped[float] = mapped_column(Float)
    interval_hit_rate: Mapped[float] = mapped_column(Float)
    sample_size: Mapped[int]
    calculated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
