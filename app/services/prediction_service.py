"""Single code path for creating a live ensemble forecast.

Used by both the scheduler job (00:10 UTC) and the POST /predict endpoint, so
numbers produced on demand and numbers produced on schedule can never drift.
Commits belong to the caller; the service only flushes.
"""

from datetime import UTC, datetime
from decimal import Decimal

from loguru import logger
from sqlalchemy.orm import Session

from app.models.coin import Coin
from app.models.dto import PricePoint
from app.models.prediction import Prediction
from app.repositories.accuracy_repo import get_metric, get_sigmas
from app.repositories.news_repo import recent_news
from app.repositories.prediction_repo import add_prediction
from app.repositories.price_repo import get_last_n
from app.services.evaluator import ENSEMBLE
from app.services.predictor import TRAIN_WINDOW_DAYS, confidence_from_history, predict
from app.services.sentiment import average_sentiment, match_coin
from app.services.summarizer import build_summary


def create_prediction_for_coin(
    session: Session,
    coin: Coin,
    horizon_days: int,
    now: datetime | None = None,
) -> Prediction | None:
    """Forecast one coin and persist it; None when history is insufficient."""
    if now is None:
        now = datetime.now(tz=UTC)

    rows = get_last_n(session, coin.id, TRAIN_WINDOW_DAYS)
    if len(rows) < TRAIN_WINDOW_DAYS:
        logger.warning(
            "prediction {}: {} candles stored, need {}, skipping",
            coin.symbol, len(rows), TRAIN_WINDOW_DAYS,
        )
        return None

    price_points = [
        PricePoint(
            captured_at=row.captured_at,
            price=row.price,
            volume_24h=row.volume_24h,
            market_cap=row.market_cap,
        )
        for row in rows
    ]
    sigmas = get_sigmas(session, coin.id)

    coin_news = [
        item for item in recent_news(session, days=7) if match_coin(item.title) == coin.symbol
    ]
    sentiment = average_sentiment(coin_news, days=7, now=now)

    ensemble_metric = get_metric(session, ENSEMBLE, coin.id)
    confidence = confidence_from_history(
        ensemble_metric.sample_size if ensemble_metric else 0,
        ensemble_metric.interval_hit_rate if ensemble_metric else None,
    )

    result = predict(
        price_points,
        news_sentiment=sentiment,
        model_sigmas=sigmas,
        horizon_days=horizon_days,
        confidence=confidence,
        now=now,
    )
    factors = dict(result.factors)
    factors["news"]["news_count_7d"] = len(coin_news)

    summary = build_summary(result, coin.symbol)
    prediction = Prediction(
        coin_id=coin.id,
        created_at=now,
        target_date=result.target_date,
        horizon_days=result.horizon_days,
        model_name=ENSEMBLE,
        predicted_price=Decimal(str(result.predicted_price)),
        interval_low=Decimal(str(result.interval_low)),
        interval_high=Decimal(str(result.interval_high)),
        confidence=result.confidence,
        direction=result.direction,
        sentiment_adjustment=result.sentiment_adjustment,
        risk_level=result.risk_level,
        risk_reason=result.risk_reason,
        factors=factors,
        summary=summary.text,
        summary_cached=summary.llm_raw,
    )
    add_prediction(session, prediction)
    return prediction
