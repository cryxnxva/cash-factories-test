from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.accuracy_metric import AccuracyMetric
from app.models.dto import PricePoint
from app.models.prediction import Prediction
from app.repositories.accuracy_repo import get_sigmas
from app.repositories.price_repo import upsert_prices
from app.services.evaluator import evaluate_matured, recompute_metrics


def _utc_today() -> date:
    return datetime.now(tz=UTC).date()


def _candle(session: Session, coin_id: int, source_id: int, day: date, price: str) -> None:
    point = PricePoint(
        captured_at=day,
        price=Decimal(price),
        volume_24h=Decimal("1"),
        market_cap=None,
    )
    upsert_prices(session, coin_id, source_id, [point])


def _prediction(
    coin_id: int,
    target_date: date,
    predicted: str,
    low: str,
    high: str,
    factors: dict[str, Any] | None = None,
) -> Prediction:
    return Prediction(
        coin_id=coin_id,
        created_at=datetime.now(tz=UTC) - timedelta(days=10),
        target_date=target_date,
        horizon_days=7,
        model_name="ensemble",
        predicted_price=Decimal(predicted),
        interval_low=Decimal(low),
        interval_high=Decimal(high),
        confidence=0.8,
        direction="up",
        sentiment_adjustment=0.0,
        risk_level="LOW",
        risk_reason="test",
        factors=factors or {"models": []},
    )


def _factors(models: list[dict[str, Any]]) -> dict[str, Any]:
    return {"models": models}


# --- evaluate_matured ---


def test_matured_predictions_resolve_to_hit_or_miss(session: Session, seeded_ids):
    source_id, coin_id = seeded_ids
    yesterday = _utc_today() - timedelta(days=1)
    day_before = _utc_today() - timedelta(days=2)
    _candle(session, coin_id, source_id, yesterday, "100")
    _candle(session, coin_id, source_id, day_before, "90")  # exactly the low bound

    hit_case = _prediction(coin_id, yesterday, "105", "90", "110")     # actual 100 inside
    miss_case = _prediction(coin_id, yesterday, "80", "60", "85")      # actual 100 above band
    # candle for day_before IS the low bound: inclusive comparison must hit
    boundary_hit = _prediction(coin_id, day_before, "85", "90", "110")
    today_case = _prediction(coin_id, _utc_today(), "100", "90", "110")
    no_candle_case = _prediction(coin_id, yesterday - timedelta(days=20), "100", "90", "110")
    session.add_all([hit_case, miss_case, boundary_hit, today_case, no_candle_case])
    session.flush()

    evaluated = evaluate_matured(session)

    assert evaluated == 3  # today stays pending; missing candle stays pending
    assert hit_case.status == "hit"
    assert miss_case.status == "miss"
    assert boundary_hit.status == "hit"  # inclusive bounds
    assert hit_case.actual_price == Decimal("100")
    assert hit_case.evaluated_at is not None
    assert today_case.status == "pending"
    assert no_candle_case.status == "pending"


def test_evaluate_is_idempotent(session: Session, seeded_ids):
    source_id, coin_id = seeded_ids
    yesterday = _utc_today() - timedelta(days=1)
    _candle(session, coin_id, source_id, yesterday, "100")
    session.add(_prediction(coin_id, yesterday, "105", "90", "110"))
    session.flush()

    assert evaluate_matured(session) == 1
    assert evaluate_matured(session) == 0  # already resolved rows are skipped


# --- recompute_metrics ---


def test_metrics_match_hand_computed_values(session: Session, seeded_ids):
    source_id, coin_id = seeded_ids
    yesterday = _utc_today() - timedelta(days=1)
    day_before = _utc_today() - timedelta(days=2)
    _candle(session, coin_id, source_id, yesterday, "100")
    _candle(session, coin_id, source_id, day_before, "100")

    # ensemble bands: first contains actual 100 (hit), second [125,140] misses it
    # errors vs actuals: +5 and +30 -> MAE 17.5, RMSE sqrt((25+900)/2), hit rate 0.5,
    # MAPE (5% + 30%) / 2 = 17.5%
    factors_a = _factors([{"name": "sma", "forecast": 102.0, "sigma": 20.0}])
    factors_b = _factors([{"name": "sma", "forecast": 104.0, "sigma": 20.0}])
    session.add_all([
        _prediction(coin_id, yesterday, "105", "95", "115", factors_a),
        _prediction(coin_id, day_before, "130", "125", "140", factors_b),
    ])
    session.flush()

    evaluate_matured(session)
    recompute_metrics(session)
    session.flush()

    metrics = {
        row.model_name: row
        for row in session.scalars(
            select(AccuracyMetric).where(AccuracyMetric.coin_id == coin_id)
        ).all()
    }

    ensemble = metrics["ensemble"]
    assert ensemble.sample_size == 2
    assert ensemble.mae == pytest.approx(17.5)
    assert ensemble.rmse == pytest.approx(((5**2 + 30**2) / 2) ** 0.5)
    assert ensemble.interval_hit_rate == pytest.approx(0.5)
    assert ensemble.mape == pytest.approx(17.5)

    sma = metrics["sma"]
    # sma forecasts 102 and 104 vs actuals 100/100 -> errors 2 and 4
    assert sma.mae == pytest.approx(3.0)
    assert sma.rmse == pytest.approx(((4 + 16) / 2) ** 0.5)
    assert sma.interval_hit_rate == 1.0  # both errors inside +-1.2816*20 band
    assert sma.sample_size == 2


def test_metrics_written_per_coin_and_globally(session: Session, seeded_ids):
    source_id, coin_id = seeded_ids
    yesterday = _utc_today() - timedelta(days=1)
    _candle(session, coin_id, source_id, yesterday, "100")
    factors = _factors([{"name": "ema", "forecast": 101.0, "sigma": 10.0}])
    session.add(_prediction(coin_id, yesterday, "103", "95", "115", factors))
    session.flush()
    evaluate_matured(session)
    recompute_metrics(session)

    per_coin = session.scalars(
        select(AccuracyMetric).where(AccuracyMetric.coin_id == coin_id)
    ).all()
    global_rows = session.scalars(
        select(AccuracyMetric).where(AccuracyMetric.coin_id.is_(None))
    ).all()

    assert {row.model_name for row in per_coin} >= {"ensemble", "ema"}
    assert {row.model_name for row in global_rows} >= {"ensemble", "ema"}
    global_ensemble = next(r for r in global_rows if r.model_name == "ensemble")
    assert global_ensemble.sample_size == 1


def test_get_sigmas_sees_recomputed_rmse(session: Session, seeded_ids):
    source_id, coin_id = seeded_ids
    yesterday = _utc_today() - timedelta(days=1)
    _candle(session, coin_id, source_id, yesterday, "100")
    factors = _factors([{"name": "linreg", "forecast": 110.0, "sigma": 1.0}])
    session.add(_prediction(coin_id, yesterday, "110", "95", "125", factors))
    session.flush()

    evaluate_matured(session)
    recompute_metrics(session)

    # linreg error is exactly +10 -> rmse 10 regardless of the stale sigma 1.0
    sigmas = get_sigmas(session, coin_id)
    assert sigmas["linreg"] == pytest.approx(10.0)


def test_empty_state_writes_nothing(session: Session, seeded_ids):
    recompute_metrics(session)
    assert session.scalars(select(AccuracyMetric)).all() == []
