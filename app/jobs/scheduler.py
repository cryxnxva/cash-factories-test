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
from functools import wraps

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger
from loguru import logger
from sqlalchemy.orm import Session, sessionmaker

from app.config import get_settings
from app.database import SessionLocal
from app.models.coin import Coin
from app.models.dto import ScoredNews
from app.repositories.news_repo import insert_news_if_new
from app.repositories.price_repo import upsert_prices
from app.services.backfill import seed_static_data
from app.services.coingecko import fetch_daily_prices
from app.services.evaluator import evaluate_matured, recompute_metrics
from app.services.prediction_service import create_prediction_for_coin
from app.services.rss_reader import fetch_news
from app.services.sentiment import score_title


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
        for symbol in settings.tracked_coins:
            try:
                coin = session.get(Coin, static["coins"][symbol])
                prediction = create_prediction_for_coin(
                    session,
                    coin=coin,
                    horizon_days=settings.prediction_horizon_days,
                    now=now,
                )
                if prediction is None:
                    continue  # short history already logged by the service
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
        # dead config without a persistent jobstore; kept for future migration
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
