from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.coin import Coin
from app.models.source import Source
from app.services.backfill import BACKTEST_POINTS, backtest_series, seed_static_data


def _series(n: int = 96) -> list[tuple[date, float]]:
    """Closes equal to their index: a perfect ramp where linreg is exact."""
    base_day = date(2026, 1, 1)
    return [(base_day + timedelta(days=i), float(i)) for i in range(n)]


def test_backtest_produces_expected_number_of_points():
    points = backtest_series(_series(96), horizon=7)

    assert len(points) == BACKTEST_POINTS
    assert all(point.status in ("hit", "miss") for point in points)


def test_backtest_first_point_uses_baseline_confidence():
    points = backtest_series(_series(96), horizon=7)

    assert points[0].confidence == pytest.approx(0.80)


def test_backtest_confidence_becomes_empirical_after_maturity_gate():
    horizon_days = 7
    points = backtest_series(_series(96), horizon=horizon_days)

    # at point index k only targets of points 0..k-horizon have matured
    for index, point in enumerate(points):
        resolved = max(0, index - horizon_days)
        if resolved < 10:
            assert point.confidence == pytest.approx(0.80), f"index {index}"
        else:
            visible = points[: index - horizon_days]
            expected = sum(1 for p in visible if p.status == "hit") / len(visible)
            assert point.confidence == pytest.approx(expected), f"index {index}"


def test_backtest_weights_shift_toward_accurate_model():
    # on a perfect ramp linreg error collapses to zero -> once sigmas activate
    # (after the maturity gate plus 5 samples) linreg dominates the weights
    points = backtest_series(_series(96), horizon=7)

    assert points[0].weights["linreg"] == pytest.approx(1 / 3)
    assert points[-1].weights["linreg"] > points[0].weights["linreg"]
    assert sum(points[-1].weights.values()) == pytest.approx(1.0)


def test_backtest_target_is_horizon_days_after_window_end():
    series = _series(96)
    horizon_days = 7

    first_point = backtest_series(series, horizon=7)[0]

    window_last_day = series[59][0]  # first window covers indices 0..59
    assert first_point.created_at == datetime.combine(
        window_last_day, datetime.min.time(), tzinfo=UTC
    )
    assert (first_point.target_date - window_last_day).days == horizon_days


def test_seed_static_data_is_idempotent(session: Session):
    first = seed_static_data(session)
    second = seed_static_data(session)

    sources = session.scalars(select(Source)).all()
    coins = session.scalars(select(Coin)).all()
    assert len(sources) == 2  # coingecko + rss
    assert len(coins) == 3  # BTC, ETH, SOL from default settings
    assert second["coins"] == first["coins"]
    assert second["source_id"] == first["source_id"]
