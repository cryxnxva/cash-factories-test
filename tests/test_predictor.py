import math
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from app.models.dto import PricePoint
from app.services.predictor import (
    BASELINE_CONFIDENCE,
    TRAIN_WINDOW_DAYS,
    Z_80,
    calculate_ema,
    calculate_linear_regression,
    calculate_sma,
    confidence_from_history,
    daily_volatility,
    ensemble_weights,
    predict,
)


def _series(n: int = 60, base: float = 100.0, step: float = 1.0) -> list[PricePoint]:
    today = datetime.now(tz=UTC).date()
    return [
        PricePoint(
            captured_at=today - timedelta(days=n - 1 - i),
            price=Decimal(str(base + step * i)),
            volume_24h=Decimal("1000"),
            market_cap=None,
        )
        for i in range(n)
    ]


# --- SMA ---


def test_sma_is_mean_of_last_window():
    assert calculate_sma([1, 2, 3, 4, 5, 6, 7, 8, 9, 10], window=5) == 8.0


def test_sma_ignores_values_outside_window():
    assert calculate_sma([100, 1, 2, 3, 4], window=3) == 3.0


def test_sma_window_larger_than_series_uses_all_points():
    assert calculate_sma([2, 4], window=10) == 3.0


def test_sma_rejects_non_positive_window():
    with pytest.raises(ValueError):
        calculate_sma([1, 2, 3], window=0)


# --- linear regression ---


def test_linreg_recovers_exact_line():
    # y = 2x + 1 for x = 0..4
    assert calculate_linear_regression([1, 3, 5, 7, 9]) == pytest.approx((2.0, 1.0))


def test_linreg_matches_hand_computed_ols():
    # n=4: Sx=6, Sy=12, Sxy=25, Sxx=14 -> b=(100-72)/(56-36)=1.4, a=(12-1.4*6)/4=0.9
    slope, intercept = calculate_linear_regression([1, 2, 4, 5])
    assert slope == pytest.approx(1.4)
    assert intercept == pytest.approx(0.9)


def test_linreg_of_constant_series_has_zero_slope():
    slope, intercept = calculate_linear_regression([5, 5, 5])
    assert slope == 0.0
    assert intercept == pytest.approx(5.0)


# --- EMA ---


def test_ema_hand_computed_two_points():
    # alpha = 2/(3+1) = 0.5; EMA_0 = P_0; EMA_1 = 0.5*200 + 0.5*100
    assert calculate_ema([100, 200], window=3) == pytest.approx(150.0)


def test_ema_of_constant_series_is_constant():
    assert calculate_ema([7, 7, 7, 7], window=14) == pytest.approx(7.0)


def test_ema_alpha_one_collapses_to_last_price():
    assert calculate_ema([10, 20, 50], window=1) == pytest.approx(50.0)


# --- ensemble weights ---


def test_weights_follow_inverse_variance():
    weights = ensemble_weights({"sma": 1, "linreg": 2, "ema": 2})
    # inverse squares: 1, 0.25, 0.25 -> normalized by 1.5
    assert weights["sma"] == pytest.approx(2 / 3)
    assert weights["linreg"] == pytest.approx(1 / 6)
    assert weights["ema"] == pytest.approx(1 / 6)


def test_weight_decreases_as_sigma_grows():
    base = ensemble_weights({"sma": 1, "linreg": 2, "ema": 2})
    shifted = ensemble_weights({"sma": 3, "linreg": 2, "ema": 2})
    assert shifted["sma"] < base["sma"]
    assert shifted["linreg"] > base["linreg"]


def test_missing_sigma_falls_back_to_equal_weights():
    weights = ensemble_weights({})
    assert all(w == pytest.approx(1 / 3) for w in weights.values())


def test_partial_sigmas_fall_back_to_equal_weights():
    weights = ensemble_weights({"sma": 1})
    assert all(w == pytest.approx(1 / 3) for w in weights.values())


def test_non_positive_sigma_counts_as_missing():
    weights = ensemble_weights({"sma": 0, "linreg": -5, "ema": 10})
    assert all(w == pytest.approx(1 / 3) for w in weights.values())


# --- daily volatility ---


def test_volatility_zero_for_constant_prices():
    assert daily_volatility([100] * 31) == pytest.approx(0.0)


def test_volatility_none_for_short_series():
    assert daily_volatility([100, 101]) is None


# --- confidence ---


def test_confidence_baseline_below_sample_threshold():
    assert confidence_from_history(9, 0.95) == BASELINE_CONFIDENCE


def test_confidence_empirical_once_enough_samples():
    assert confidence_from_history(10, 0.73) == pytest.approx(0.73)


def test_confidence_clamped_to_unit_interval():
    assert confidence_from_history(10, 1.5) == 1.0
    assert confidence_from_history(10, None) == BASELINE_CONFIDENCE


# --- predict integration ---


EQUAL_SIGMAS = {"sma": 10.0, "linreg": 10.0, "ema": 10.0}


def test_predict_requires_full_training_window():
    with pytest.raises(ValueError, match="at least"):
        predict(_series(TRAIN_WINDOW_DAYS - 1), None, EQUAL_SIGMAS)


def test_predict_flat_market_stays_flat_and_symmetric_interval():
    result = predict(_series(base=100.0, step=0.0), None, EQUAL_SIGMAS)

    assert result.direction == "flat"
    assert result.sma_forecast == pytest.approx(100.0)
    assert result.ensemble_price == pytest.approx(100.0)
    assert result.sentiment_adjustment == 0.0
    assert result.interval_high - result.ensemble_price == pytest.approx(
        result.ensemble_price - result.interval_low
    )
    assert result.interval_high - result.ensemble_price == pytest.approx(Z_80 * result.sigma_ens)


def test_predict_rising_market_points_up_with_exact_models():
    # linreg-dominant sigmas: on a ramp the lagging sma/ema drag a flat-weight
    # ensemble below spot, so the trend signal must come from the accurate model
    sigmas = {"sma": 100.0, "linreg": 1.0, "ema": 100.0}
    prices = _series(base=100.0, step=1.0)
    result = predict(prices, None, sigmas)

    closes = [float(p.price) for p in prices]
    assert result.sma_forecast == pytest.approx(sum(closes[-14:]) / 14)
    # slope is exactly 1.0, forecast at x = 59 + horizon 7 -> 100 + 66
    assert result.linreg_forecast == pytest.approx(166.0)
    # for an arithmetic ramp steady-state EMA equals SMA
    assert result.ema_forecast == pytest.approx(result.sma_forecast, abs=0.5)
    assert result.direction == "up"
    assert result.target_date == prices[-1].captured_at + timedelta(days=7)

    # sigma_ens = sqrt(sum(w^2 * sigma^2)) recomputed from the same inputs
    inv = {name: 1.0 / s**2 for name, s in sigmas.items()}
    total = sum(inv.values())
    weights = {name: value / total for name, value in inv.items()}
    expected_sigma = math.sqrt(sum(weights[n] ** 2 * s**2 for n, s in sigmas.items()))
    assert result.sigma_ens == pytest.approx(expected_sigma)
    assert result.factors["models"][1]["weight"] > 0.9  # linreg dominates


def test_predict_rejects_non_positive_prices():
    prices = _series(base=0.0, step=1.0)
    with pytest.raises(ValueError, match="positive"):
        predict(prices, None, EQUAL_SIGMAS)


def test_identical_forecasts_cold_start_keeps_non_degenerate_interval():
    # no sigmas + flat market -> all forecasts identical; the spread floor must
    # keep the interval from collapsing to [p, p]
    result = predict(_series(step=0.0), None, {})

    assert result.sigma_ens > 0
    assert result.interval_high > result.interval_low


def test_predict_positive_sentiment_pushes_price_up_within_half_percent():
    base_result = predict(_series(step=1.0), None, EQUAL_SIGMAS)
    pushed = predict(_series(step=1.0), 1.0, EQUAL_SIGMAS)

    assert pushed.sentiment_adjustment == pytest.approx(0.005)
    assert pushed.predicted_price == pytest.approx(base_result.ensemble_price * 1.005)


def test_predict_negative_sentiment_pulls_price_down():
    pulled = predict(_series(step=1.0), -1.0, EQUAL_SIGMAS)
    base_result = predict(_series(step=1.0), None, EQUAL_SIGMAS)

    assert pulled.predicted_price == pytest.approx(base_result.ensemble_price * 0.995)


def test_predict_factors_record_every_model_trace():
    result = predict(_series(step=1.0), 0.5, {"sma": 5.0, "linreg": 10.0, "ema": 20.0})

    models = result.factors["models"]
    assert [m["name"] for m in models] == ["sma", "linreg", "ema"]
    assert all(m["forecast"] > 0 for m in models)
    assert models[0]["sigma"] == 5.0
    assert sum(m["weight"] for m in models) == pytest.approx(1.0)
    assert result.factors["news"]["avg_sentiment_7d"] == 0.5
    assert result.factors["window_days"] == 60


def test_predict_risk_triggers_fire_independently():
    # fresh data, calm market, agreeing models -> LOW
    calm = predict(_series(step=0.0), None, EQUAL_SIGMAS)
    assert calm.risk_level == "LOW"
    assert calm.risk_reason == "все индикаторы в норме"

    # stale candle alone -> MEDIUM
    now = datetime.now(tz=UTC) + timedelta(days=3)
    stale = predict(_series(step=0.0), None, EQUAL_SIGMAS, now=now)
    assert stale.risk_level == "MEDIUM"
    assert "старше" in stale.risk_reason

    # stale candle + negative news -> HIGH
    worse = predict(_series(step=0.0), -0.5, EQUAL_SIGMAS, now=now)
    assert worse.risk_level == "HIGH"
    assert "новостной фон" in worse.risk_reason
