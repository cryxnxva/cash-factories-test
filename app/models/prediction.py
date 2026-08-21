from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import Date, DateTime, Float, ForeignKey, Index, Numeric, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.models.types import JSON_VARIANT


class Prediction(Base):
    """A single ensemble forecast with full factor traceability.

    factors JSONB is mandatory for every stored prediction: it records each
    model's forecast, weight and sigma plus the news sentiment adjustment,
    which is what makes the predicted price reproducible from raw data.
    """

    __tablename__ = "predictions"
    __table_args__ = (
        Index("ix_predictions_status_target", "status", "target_date"),
        Index("ix_predictions_coin_created", "coin_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    coin_id: Mapped[int] = mapped_column(ForeignKey("coins.id"))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    target_date: Mapped[date] = mapped_column(Date)
    horizon_days: Mapped[int]
    model_name: Mapped[str] = mapped_column(String(50), default="ensemble")

    predicted_price: Mapped[Decimal] = mapped_column(Numeric(20, 8))
    interval_low: Mapped[Decimal] = mapped_column(Numeric(20, 8))
    interval_high: Mapped[Decimal] = mapped_column(Numeric(20, 8))
    confidence: Mapped[float] = mapped_column(Float)  # [0, 1]
    direction: Mapped[str] = mapped_column(String(10))  # 'up' | 'down' | 'flat'
    sentiment_adjustment: Mapped[float] = mapped_column(Float)

    risk_level: Mapped[str] = mapped_column(String(10))  # 'LOW' | 'MEDIUM' | 'HIGH'
    risk_reason: Mapped[str] = mapped_column(Text)
    factors: Mapped[dict[str, Any]] = mapped_column(JSON_VARIANT)

    summary: Mapped[str | None] = mapped_column(Text)
    summary_cached: Mapped[str | None] = mapped_column(Text)

    status: Mapped[str] = mapped_column(String(20), default="pending")
    actual_price: Mapped[Decimal | None] = mapped_column(Numeric(20, 8))
    evaluated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
