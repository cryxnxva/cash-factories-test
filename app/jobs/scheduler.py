"""Background jobs on a BackgroundScheduler (sync SQLAlchemy, session per run).

Schedule (all UTC) - the ordering is load-bearing:
  00:05 fetch_prices      daily candles land in the DB
  00:10 make_predictions  forecasts computed from those fresh candles
  01:10 evaluate          matured targets checked once the day is closed
  every 30m fetch_news    sentiment input for the next forecast round

Every job owns its session lifecycle and swallows its own failures: one broken
job must never take down the app or its siblings. Idempotency comes from the
UNIQUE constraints underneath - a retried job cannot duplicate data.
"""

from contextlib import contextmanager
from datetime import UTC, datetime
from decimal import Decimal
from functools import wraps

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger
from loguru import logger
from sqlalchemy.orm import Session, sessionmaker

from app.config import get_settings
from app.database import SessionLocal
from app.models.dto import PricePoint, ScoredNews
from app.models.prediction import Prediction
from app.repositories.accuracy_repo import get_metric, get_sigmas
from app.repositories.news_repo import insert_news_if_new, recent_news
from app.repositories.prediction_repo import add_prediction
from app.repositories.price_repo import get_last_n, upsert_prices
from app.services.backfill import seed_static_data
from app.services.coingecko import fetch_daily_prices
from app.services.evaluator import ENSEMBLE, evaluate_matured, recompute_metrics
from app.services.predictor import TRAIN_WINDOW_DAYS, confidence_from_history, predict
from app.services.rss_reader import fetch_news
from app.services.sentiment import average_sentiment, match_coin, score_title
from app.services.summarizer import build_summary


@contextmanager
def _job_session(session_factory: sessionmaker):
    """Own session per run: commit on success, rollback+re-raise on failure."""
    session: Session = session_factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def collect_prices_job(session_factory=SessionLocal) -> None:
    """Pull daily candles for every tracked coin into price_history."""
    settings = get_settings()
    with _job_session(session_factory) as session:
        static = seed_static_data(session)
        # pin static rows immediately: without this commit a later per-coin
        # rollback would wipe the seeds while `static` still holds their ids
        session.commit()
        total_new = 0
        for symbol, coingecko_id in settings.tracked_coins.items():
            try:
                points = fetch_daily_prices(coingecko_id, settings.backfill_days)
                inserted = upsert_prices(
                    session,
                    coin_id=static["coins"][symbol],
                    source_id=static["source_id"],
                    points=points,
                )
                session.commit()
                total_new += inserted
                logger.info("job fetch_prices {}: {} new candles", symbol, inserted)
            except Exception:
                session.rollback()
                logger.exception("job fetch_prices {}: collection failed", symbol)
        logger.info("job fetch_prices complete: {} new candles total", total_new)


def collect_news_job(session_factory=SessionLocal) -> None:
    """Score fresh feed entries with the lexicon and store new ones only."""
    with _job_session(session_factory) as session:
        static = seed_static_data(session)
        session.commit()
        raw_items = fetch_news()
        scored = [
            ScoredNews(
                title=item.title,
                url=item.url,
                published_at=item.published_at,
                sentiment_score=score_title(item.title),
            )
            for item in raw_items
        ]
        inserted = insert_news_if_new(session, static["news_source_id"], scored)
        logger.info("job fetch_news complete: {} new items", inserted)


def make_predictions_job(session_factory=SessionLocal) -> None:
    """Run the ensemble for every coin with enough history."""
    settings = get_settings()
    now = datetime.now(tz=UTC)
    with _job_session(session_factory) as session:
        static = seed_static_data(session)
        session.commit()
        recent_items = recent_news(session, days=7)
        for symbol in settings.tracked_coins:
            try:
                prediction = _predict_for_coin(
                    session, static, symbol, recent_items, settings.prediction_horizon_days, now
                )
                if prediction is None:
                    continue
                session.commit()
                logger.info(
                    "job make_predictions {}: {} for {} (confidence {:.0%})",
                    symbol,
                    prediction.predicted_price,
                    prediction.target_date,
                    prediction.confidence,
                )
            except Exception:
                session.rollback()
                logger.exception("job make_predictions {}: failed", symbol)


def _predict_for_coin(
    session: Session,
    static: dict,
    symbol: str,
    recent_items: list,
    horizon_days: int,
    now: datetime,
) -> Prediction | None:
    """Build and persist one ensemble forecast; None when history is short."""
    coin_id = static["coins"][symbol]
    rows = get_last_n(session, coin_id, TRAIN_WINDOW_DAYS)
    if len(rows) < TRAIN_WINDOW_DAYS:
        logger.warning(
            "job make_predictions {}: {} candles stored, need {}, skipping",
            symbol, len(rows), TRAIN_WINDOW_DAYS,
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
    sigmas = get_sigmas(session, coin_id)

    coin_news = [item for item in recent_items if match_coin(item.title) == symbol]
    sentiment = average_sentiment(coin_news, days=7, now=now)

    ensemble_metric = get_metric(session, ENSEMBLE, coin_id)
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

    summary = build_summary(result, symbol)
    prediction = Prediction(
        coin_id=coin_id,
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


def evaluate_predictions_job(session_factory=SessionLocal) -> None:
    """Resolve matured predictions against facts, then refresh all metrics."""
    with _job_session(session_factory) as session:
        evaluated = evaluate_matured(session)
        recompute_metrics(session)
        logger.info("job evaluate_predictions complete: {} resolved", evaluated)


def _safe_job(job_fn):
    """Structured log line for any escapee exception before APScheduler sees it."""
    @wraps(job_fn)
    def wrapper() -> None:
        try:
            job_fn()
        except Exception:
            logger.exception("job failed name={}", job_fn.__name__)

    return wrapper


def build_scheduler() -> BackgroundScheduler:
    scheduler = BackgroundScheduler(timezone="UTC")
    defaults = {
        "max_instances": 1,
        "coalesce": True,
        "misfire_grace_time": 3600,
        "replace_existing": True,
    }
    scheduler.add_job(
        _safe_job(collect_prices_job),
        CronTrigger(hour=0, minute=5, timezone="UTC"),
        id="fetch_prices",
        **defaults,
    )
    scheduler.add_job(
        _safe_job(collect_news_job),
        IntervalTrigger(minutes=30),
        id="fetch_news",
        **defaults,
    )
    scheduler.add_job(
        _safe_job(make_predictions_job),
        CronTrigger(hour=0, minute=10, timezone="UTC"),
        id="make_predictions",
        **defaults,
    )
    scheduler.add_job(
        _safe_job(evaluate_predictions_job),
        CronTrigger(hour=1, minute=10, timezone="UTC"),
        id="evaluate_predictions",
        **defaults,
    )
    return scheduler
