"""First-run bootstrap: seed static rows, load price history, run the backtest.

The backtest replays the ensemble over trailing history with ONLINE weight
evolution: sigmas start unknown (equal weights) and update after every resolved
point, so retrospective predictions never see their own future. Resulting rows
go through the same evaluator path as live ones - numbers reconcile by design.

Entry point: python -m app.services.backfill (make seed).
"""

from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal

from loguru import logger
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import SessionLocal
from app.models.coin import Coin
from app.models.prediction import Prediction
from app.models.source import Source
from app.repositories.prediction_repo import add_prediction, list_for_coin
from app.repositories.price_repo import get_history, upsert_prices
from app.services.coingecko import fetch_daily_prices
from app.services.evaluator import ENSEMBLE, recompute_metrics
from app.services.predictor import (
    RAW_MODELS,
    TRAIN_WINDOW_DAYS,
    Z_80,
    calculate_ema,
    calculate_linear_regression,
    calculate_sma,
    classify_direction,
    combine_forecasts,
    confidence_from_history,
)

BACKTEST_POINTS = 30
MIN_SIGMA_SAMPLES = 5  # errors per model before its RMSE starts steering weights
# a perfect model computes rmse=0, which must stay distinguishable from the
# 0.0 "not enough samples" sentinel - hence the floor
SIGMA_FLOOR = 1e-6


@dataclass(frozen=True, slots=True)
class BacktestPoint:
    created_at: datetime
    target_date: date
    current_price: float
    forecasts: dict[str, float]
    weights: dict[str, float]
    sigmas: dict[str, float]
    ensemble_price: float
    sigma_ens: float
    predicted_price: float
    direction: str
    confidence: float
    status: str
    actual: float


def seed_static_data(session: Session) -> dict:
    """Idempotent sources/coins bootstrap from env config."""
    settings = get_settings()

    if session.scalar(select(Source).where(Source.name == "coingecko")) is None:
        session.add(Source(name="coingecko", type="price", url=settings.coingecko_base_url))
    if session.scalar(select(Source).where(Source.name == "rss")) is None:
        session.add(Source(name="rss", type="news", url=settings.rss_feeds[:500]))
    session.flush()

    coin_ids: dict[str, int] = {}
    for symbol, coingecko_id in settings.tracked_coins.items():
        coin = session.scalar(select(Coin).where(Coin.symbol == symbol))
        if coin is None:
            coin = Coin(symbol=symbol, name=symbol, coingecko_id=coingecko_id)
            session.add(coin)
            session.flush()
        coin_ids[symbol] = coin.id
    coingecko_source_id = session.scalar(select(Source.id).where(Source.name == "coingecko"))
    news_source_id = session.scalar(select(Source.id).where(Source.name == "rss"))
    return {
        "source_id": coingecko_source_id,
        "news_source_id": news_source_id,
        "coins": coin_ids,
    }


def _rmse(errors: list[tuple[float, float]]) -> float:
    return (sum((f - a) ** 2 for f, a in errors) / len(errors)) ** 0.5


def backtest_series(series: list[tuple[date, float]], horizon: int) -> list[BacktestPoint]:
    """Replay the ensemble over ascending (day, close) tuples.

    Sigmas evolve online with MATURITY GATING: a point's errors join the
    running sample only once its target day lies strictly before a later
    window's end - exactly what a live forecaster could have known. A model's
    RMSE steers weights only after MIN_SIGMA_SAMPLES such resolved errors;
    before that the ensemble runs on equal thirds and sigma_ens equals the
    forecast spread.
    """
    n = len(series)
    first_i = max(TRAIN_WINDOW_DAYS, n - horizon - BACKTEST_POINTS + 1)

    running: dict[str, list[tuple[float, float]]] = {name: [] for name in RAW_MODELS}
    running[ENSEMBLE] = []
    # outcomes not yet visible to the current window:
    # (target_day, per-model forecasts, actual, status)
    unresolved: list[tuple[date, dict[str, float], float, str]] = []
    points: list[BacktestPoint] = []
    resolved = 0
    hit_count = 0

    for i in range(first_i, n - horizon + 1):
        window = series[i - TRAIN_WINDOW_DAYS:i]
        window_end_day = window[-1][0]
        target_day, actual = series[i + horizon - 1]

        # release outcomes whose target day has fully passed before this window;
        # both counters move together here - never count an unreleased outcome
        while unresolved and unresolved[0][0] < window_end_day:
            _, past_forecasts, past_actual, past_status = unresolved.pop(0)
            running[ENSEMBLE].append((past_forecasts[ENSEMBLE], past_actual))
            for name in RAW_MODELS:
                running[name].append((past_forecasts[name], past_actual))
            resolved += 1
            hit_count += past_status == "hit"

        closes = [close for _, close in window]
        slope, intercept = calculate_linear_regression(closes)
        forecasts = {
            "sma": calculate_sma(closes),
            "linreg": intercept + slope * (len(closes) - 1 + horizon),
            "ema": calculate_ema(closes),
        }
        sigmas = {
            name: max(_rmse(running[name]), SIGMA_FLOOR)
            if len(running[name]) >= MIN_SIGMA_SAMPLES
            else 0.0
            for name in RAW_MODELS
        }
        weights, ensemble_price, sigma_ens = combine_forecasts(forecasts, sigmas)

        current = window[-1][1]
        direction = classify_direction(ensemble_price, current)
        status = "hit" if abs(actual - ensemble_price) <= Z_80 * sigma_ens else "miss"
        running_hit_rate = hit_count / resolved if resolved else None

        points.append(BacktestPoint(
            created_at=datetime.combine(window_end_day, datetime.min.time(), tzinfo=UTC),
            target_date=target_day,
            current_price=current,
            forecasts=forecasts,
            weights=weights,
            sigmas=sigmas,
            ensemble_price=ensemble_price,
            sigma_ens=sigma_ens,
            predicted_price=ensemble_price,
            direction=direction,
            confidence=confidence_from_history(resolved, running_hit_rate),
            status=status,
            actual=actual,
        ))

        # this point's own outcome becomes visible only after its target day
        own = {**forecasts, ENSEMBLE: ensemble_price}
        unresolved.append((target_day, own, actual, status))

    return points


def _persist_backtest(session: Session, coin_id: int, points: list[BacktestPoint]) -> None:
    horizon = get_settings().prediction_horizon_days
    for point in points:
        factors = {
            "models": [
                {
                    "name": name,
                    "forecast": point.forecasts[name],
                    "weight": point.weights[name],
                    "sigma": point.sigmas[name] or None,
                }
                for name in RAW_MODELS
            ],
            "ensemble_price": point.ensemble_price,
            "current_price": point.current_price,
            "news": {"avg_sentiment_7d": None, "news_count_7d": 0, "adjustment": 0.0},
            # ^ same key set as live rows (prediction_service): backtest runs
            # before any news exists, so the sentiment path is honestly zero
            "window_days": TRAIN_WINDOW_DAYS,
            "horizon_days": horizon,
        }
        prediction = Prediction(
            coin_id=coin_id,
            created_at=point.created_at,
            target_date=point.target_date,
            horizon_days=horizon,
            model_name=ENSEMBLE,
            predicted_price=Decimal(str(point.predicted_price)),
            interval_low=Decimal(str(point.ensemble_price - Z_80 * point.sigma_ens)),
            interval_high=Decimal(str(point.ensemble_price + Z_80 * point.sigma_ens)),
            confidence=point.confidence,
            direction=point.direction,
            sentiment_adjustment=0.0,
            risk_level="LOW",
            risk_reason="backfill: риск-факторы по живым данным недоступны задним числом",
            factors=factors,
            status=point.status,
            actual_price=Decimal(str(point.actual)),
            evaluated_at=point.created_at,
        )
        add_prediction(session, prediction)


def run_backfill() -> None:
    """Bootstrap entry: seeds, loads history, backtests, computes metrics."""
    settings = get_settings()
    session = SessionLocal()
    try:
        ids = seed_static_data(session)
        session.commit()

        for symbol, coingecko_id in settings.tracked_coins.items():
            coin_id = ids["coins"][symbol]
            if list_for_coin(session, coin_id, limit=1):
                logger.info("backfill {}: already seeded, skipping", symbol)
                continue

            candles = fetch_daily_prices(coingecko_id, settings.backfill_days)
            inserted = upsert_prices(session, coin_id, ids["source_id"], candles)
            session.commit()
            logger.info("backfill {}: {} new candles stored", symbol, inserted)

            history = get_history(session, coin_id)
            min_needed = TRAIN_WINDOW_DAYS + settings.prediction_horizon_days + BACKTEST_POINTS - 1
            if len(history) < min_needed:
                logger.warning(
                    "backfill {}: {} candles stored, need >= {}, skipping backtest",
                    symbol, len(history), min_needed,
                )
                continue

            series = [(row.captured_at, float(row.price)) for row in history]
            points = backtest_series(series, horizon=settings.prediction_horizon_days)
            _persist_backtest(session, coin_id, points)
            session.commit()
            logger.info("backfill {}: {} retrospective predictions stored", symbol, len(points))

        recompute_metrics(session)
        session.commit()
        logger.info("backfill complete: accuracy metrics recomputed")
    finally:
        session.close()


if __name__ == "__main__":
    run_backfill()
