from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.accuracy_metric import AccuracyMetric


def upsert_metrics(
    session: Session,
    model_name: str,
    coin_id: int | None,
    mae: float,
    rmse: float,
    mape: float,
    interval_hit_rate: float,
    sample_size: int,
) -> AccuracyMetric:
    """Create or refresh one metrics row.

    Deliberate query-then-write instead of a DB-level upsert: the UNIQUE key
    includes nullable coin_id and SQL treats NULLs as distinct, so an ON
    CONFLICT clause cannot match global (coin_id IS NULL) rows. Single-writer
    scheduler context makes the race window irrelevant.
    """
    coin_filter = (
        AccuracyMetric.coin_id.is_(None) if coin_id is None else AccuracyMetric.coin_id == coin_id
    )
    metric = session.scalar(
        select(AccuracyMetric).where(AccuracyMetric.model_name == model_name, coin_filter)
    )
    if metric is None:
        metric = AccuracyMetric(model_name=model_name, coin_id=coin_id)
        session.add(metric)
    metric.mae = mae
    metric.rmse = rmse
    metric.mape = mape
    metric.interval_hit_rate = interval_hit_rate
    metric.sample_size = sample_size
    metric.calculated_at = datetime.now(tz=UTC)
    session.flush()
    return metric


def get_metric(
    session: Session, model_name: str, coin_id: int | None
) -> AccuracyMetric | None:
    """One metrics row by exact key; NULL coin matches only the global row."""
    coin_filter = (
        AccuracyMetric.coin_id.is_(None) if coin_id is None else AccuracyMetric.coin_id == coin_id
    )
    return session.scalar(
        select(AccuracyMetric).where(AccuracyMetric.model_name == model_name, coin_filter)
    )


def list_metrics(
    session: Session,
    coin_id: int | None = ...,
    model_name: str | None = None,
) -> list[AccuracyMetric]:
    """Metrics rows with optional filters.

    coin_id uses sentinel `...` (Ellipsis): None means "only global rows",
    Ellipsis means "any coin scope". model_name filters when provided.
    """
    query = select(AccuracyMetric)
    if coin_id is not ...:
        coin_filter = (
            AccuracyMetric.coin_id.is_(None)
            if coin_id is None
            else AccuracyMetric.coin_id == coin_id
        )
        query = query.where(coin_filter)
    if model_name is not None:
        query = query.where(AccuracyMetric.model_name == model_name)
    return list(session.scalars(query).all())


def get_sigmas(session: Session, coin_id: int | None = None) -> dict[str, float]:
    """RMSE per model for one coin - the inverse-variance ensemble weights input.

    Falls back to global metrics when the coin has none yet (e.g. first live
    prediction right after a global-only backtest).
    """
    rows = session.scalars(
        select(AccuracyMetric).where(AccuracyMetric.coin_id == coin_id)
    ).all()
    if not rows and coin_id is not None:
        rows = session.scalars(
            select(AccuracyMetric).where(AccuracyMetric.coin_id.is_(None))
        ).all()
    return {row.model_name: row.rmse for row in rows}
