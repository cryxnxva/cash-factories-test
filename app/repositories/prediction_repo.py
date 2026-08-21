from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.prediction import Prediction


def add_prediction(session: Session, prediction: Prediction) -> Prediction:
    session.add(prediction)
    session.flush()
    return prediction


def get_by_id(session: Session, prediction_id: int) -> Prediction | None:
    return session.get(Prediction, prediction_id)


def get_pending_matured(session: Session, today: date) -> list[Prediction]:
    """Pending predictions whose target day has fully closed.

    Strictly less than today: the current day only has a partial candle in the
    database, evaluating against it would be premature.
    """
    return list(
        session.scalars(
            select(Prediction).where(
                Prediction.status == "pending",
                Prediction.target_date < today,
            )
        ).all()
    )


def list_for_coin(session: Session, coin_id: int, limit: int = 50) -> list[Prediction]:
    """Newest predictions for a coin (history cards and evaluation views)."""
    if limit <= 0:
        return []
    return list(
        session.scalars(
            select(Prediction)
            .where(Prediction.coin_id == coin_id)
            .order_by(Prediction.created_at.desc())
            .limit(limit)
        ).all()
    )
