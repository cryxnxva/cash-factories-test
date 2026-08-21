"""Pure forecasting math: three price models plus their weighted ensemble.

No DB, no clock, no network inside calculations - every external value
(sigmas, sentiment, current time) comes in through arguments, which keeps the
formulas unit-testable against hand-computed numbers.
"""

import math
import statistics
import sys
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

from app.models.dto import PricePoint

MODEL_SMA = "sma"
MODEL_LINREG = "linreg"
MODEL_EMA = "ema"
RAW_MODELS = (MODEL_SMA, MODEL_LINREG, MODEL_EMA)

# z-value of the central 80% of the standard normal distribution
Z_80 = 1.2816
SENTIMENT_WEIGHT = 0.005          # sentiment shifts the forecast by at most +-0.5%
DIRECTION_THRESHOLD = 0.005       # |change| below this counts as 'flat'
VOLATILITY_THRESHOLD = 0.04       # daily-return sigma above this adds risk
DISAGREEMENT_THRESHOLD = 0.03     # model spread above this adds risk
STALENESS_HOURS = 48              # candle older than this adds risk
NEGATIVE_SENTIMENT = -0.3         # news background below this adds risk
MIN_NEWS_ITEMS = 3                # fewer items -> sentiment treated as absent
BASELINE_CONFIDENCE = 0.80        # nominal coverage of the 80% interval
MIN_SAMPLES_FOR_EMPIRICAL = 10    # evaluated predictions needed to trust hit-rate
DEFAULT_WINDOW = 14
TRAIN_WINDOW_DAYS = 60
# keeps the 80% interval non-degenerate when cold-start meets identical forecasts
SIGMA_SPREAD_FLOOR = 1e-9


@dataclass(frozen=True, slots=True)
class PredictionResult:
    """Everything required to persist one Prediction row plus its factors."""

    target_date: date
    horizon_days: int
    current_price: float
    sma_forecast: float
    linreg_forecast: float
    ema_forecast: float
    ensemble_price: float
    sigma_ens: float
    interval_low: float
    interval_high: float
    sentiment_adjustment: float
    predicted_price: float
    direction: str
    confidence: float
    risk_level: str
    risk_reason: str
    volatility: float | None
    disagreement_ratio: float
    factors: dict


def calculate_sma(prices: list[float], window: int = DEFAULT_WINDOW) -> float:
    """Simple moving average of the last `window` prices (flat extrapolation)."""
    if window <= 0:
        raise ValueError("window must be positive")
    tail = prices[-min(window, len(prices)):]
    return sum(tail) / len(tail)


def calculate_linear_regression(prices: list[float]) -> tuple[float, float]:
    """OLS fit y = a + b*x on x = day index (0..n-1).

    b = (n*Sxy - Sx*Sy) / (n*Sxx - Sx^2);  a = (Sy - b*Sx) / n
    Forecast h days past the last index: a + b * (n - 1 + h).
    """
    n = len(prices)
    sx = sum(range(n))
    sy = sum(prices)
    sxy = sum(i * p for i, p in enumerate(prices))
    sxx = sum(i * i for i in range(n))
    denominator = n * sxx - sx * sx
    if denominator == 0:
        return 0.0, sy / n
    slope = (n * sxy - sx * sy) / denominator
    intercept = (sy - slope * sx) / n
    return slope, intercept


def calculate_ema(prices: list[float], window: int = DEFAULT_WINDOW) -> float:
    """Exponential moving average, alpha = 2/(window+1), seeded with P_0."""
    if window <= 0:
        raise ValueError("window must be positive")
    alpha = 2.0 / (window + 1.0)
    ema = prices[0]
    for price in prices[1:]:
        ema = alpha * price + (1.0 - alpha) * ema
    return ema


def ensemble_weights(model_sigmas: dict[str, float]) -> dict[str, float]:
    """Inverse-variance weights w_i = (1/sigma_i^2) / sum_j(1/sigma_j^2).

    Falls back to equal thirds when any raw model has no usable sigma
    (missing or non-positive), per the plan's cold-start rule.
    """
    valid = {
        name: model_sigmas[name]
        for name in RAW_MODELS
        if model_sigmas.get(name, 0.0) > 0.0
    }
    if len(valid) != len(RAW_MODELS):
        weight = 1.0 / len(RAW_MODELS)
        return {name: weight for name in RAW_MODELS}
    # the floor keeps astronomically small sigmas from underflowing to inf/NaN
    inv_sq = {
        name: 1.0 / max(sigma * sigma, sys.float_info.min)
        for name, sigma in valid.items()
    }
    total = sum(inv_sq.values())
    return {name: value / total for name, value in inv_sq.items()}


def combine_forecasts(
    forecasts: dict[str, float], model_sigmas: dict[str, float]
) -> tuple[dict[str, float], float, float]:
    """Single source of ensemble math: weights, blended price, ensemble sigma.

    sigma_ens = sqrt(sum(w_i^2 * sigma_i^2)) when every raw model has a usable
    sigma; otherwise the spread of the forecasts themselves is the honest proxy,
    floored so identical forecasts still yield a non-degenerate interval.
    """
    weights = ensemble_weights(model_sigmas)
    ensemble_price = sum(weights[name] * forecasts[name] for name in RAW_MODELS)
    if all(model_sigmas.get(name, 0.0) > 0.0 for name in RAW_MODELS):
        variance = sum(
            weights[name] ** 2 * model_sigmas[name] ** 2 for name in RAW_MODELS
        )
        sigma_ens = math.sqrt(variance)
    else:
        sigma_ens = max(statistics.pstdev(list(forecasts.values())), SIGMA_SPREAD_FLOOR)
    return weights, ensemble_price, sigma_ens


def classify_direction(predicted: float, current: float) -> str:
    """'up' | 'down' | 'flat' by the predicted move vs current price."""
    change_ratio = predicted / current - 1.0
    if change_ratio > DIRECTION_THRESHOLD:
        return "up"
    if change_ratio < -DIRECTION_THRESHOLD:
        return "down"
    return "flat"


def daily_volatility(closes: list[float], max_returns: int = 30) -> float | None:
    """Sample std of the last up-to-`max_returns` daily returns; None if <2."""
    window = closes[-(max_returns + 1):]
    if len(window) < 3:
        return None
    # pairs each price with its successor -> right side is one shorter by design
    returns = [b / a - 1.0 for a, b in zip(window, window[1:], strict=False)]
    return statistics.stdev(returns)


def assess_risk(
    volatility: float | None,
    disagreement_ratio: float,
    stale_hours: float,
    news_sentiment: float | None,
) -> tuple[str, str]:
    """Four-trigger risk score -> ('LOW'|'MEDIUM'|'HIGH', human-readable reason)."""
    triggers: list[str] = []
    if volatility is not None and volatility > VOLATILITY_THRESHOLD:
        triggers.append(f"волатильность 30д {volatility:.1%} > {VOLATILITY_THRESHOLD:.0%}")
    if disagreement_ratio > DISAGREEMENT_THRESHOLD:
        triggers.append(
            f"расхождение моделей {disagreement_ratio:.1%} > {DISAGREEMENT_THRESHOLD:.0%}"
        )
    if stale_hours > STALENESS_HOURS:
        triggers.append(f"свеча старше {stale_hours:.0f} ч (> {STALENESS_HOURS} ч)")
    if news_sentiment is not None and news_sentiment < NEGATIVE_SENTIMENT:
        triggers.append(f"новостной фон {news_sentiment:.2f} < {NEGATIVE_SENTIMENT}")

    level = ("LOW", "MEDIUM", "HIGH")[min(len(triggers), 2)]
    reason = "; ".join(triggers) if triggers else "все индикаторы в норме"
    return level, reason


def confidence_from_history(sample_size: int, hit_rate: float | None) -> float:
    """Baseline 0.80 until >=10 evaluated predictions exist, then empirical rate."""
    if sample_size < MIN_SAMPLES_FOR_EMPIRICAL or hit_rate is None:
        return BASELINE_CONFIDENCE
    return max(0.0, min(1.0, hit_rate))


def predict(
    prices: list[PricePoint],
    news_sentiment: float | None,
    model_sigmas: dict[str, float],
    horizon_days: int = 7,
    confidence: float | None = None,
    now: datetime | None = None,
) -> PredictionResult:
    """Full ensemble forecast for one coin.

    `prices` must be sorted by date ascending and cover at least
    TRAIN_WINDOW_DAYS days. `model_sigmas` maps model name -> RMSE on the
    7-day horizon (from accuracy_metrics). `news_sentiment` is the trailing
    average over coin news (None = not enough news -> zero adjustment).
    """
    if len(prices) < TRAIN_WINDOW_DAYS:
        raise ValueError(
            f"predict needs at least {TRAIN_WINDOW_DAYS} candles, got {len(prices)}"
        )
    if any(float(point.price) <= 0.0 for point in prices):
        raise ValueError("prices must be positive: ratios and returns are undefined otherwise")
    ordered = sorted(prices, key=lambda point: point.captured_at)

    closes = [float(point.price) for point in ordered]
    current_price = closes[-1]
    last_date: date = ordered[-1].captured_at

    sma_forecast = calculate_sma(closes, DEFAULT_WINDOW)
    slope, intercept = calculate_linear_regression(closes)
    linreg_forecast = intercept + slope * (len(closes) - 1 + horizon_days)
    ema_forecast = calculate_ema(closes, DEFAULT_WINDOW)

    forecasts = {MODEL_SMA: sma_forecast, MODEL_LINREG: linreg_forecast, MODEL_EMA: ema_forecast}
    weights, ensemble_price, sigma_ens = combine_forecasts(forecasts, model_sigmas)

    interval_low = ensemble_price - Z_80 * sigma_ens
    interval_high = ensemble_price + Z_80 * sigma_ens

    sentiment_adjustment = (
        max(-1.0, min(1.0, news_sentiment)) * SENTIMENT_WEIGHT
        if news_sentiment is not None
        else 0.0
    )
    predicted_price = ensemble_price * (1.0 + sentiment_adjustment)

    direction = classify_direction(predicted_price, current_price)

    if now is None:
        now = datetime.now(tz=UTC)
    stale_hours = (now - datetime.combine(last_date, datetime.min.time(), tzinfo=UTC)).total_seconds() / 3600.0  # noqa: E501
    mean_forecast = sum(forecasts.values()) / len(forecasts)
    disagreement = (max(forecasts.values()) - min(forecasts.values())) / mean_forecast
    volatility = daily_volatility(closes)

    risk_level, risk_reason = assess_risk(
        volatility, disagreement, stale_hours, news_sentiment
    )

    final_confidence = (
        BASELINE_CONFIDENCE if confidence is None else max(0.0, min(1.0, confidence))
    )

    factors = {
        "models": [
            {
                "name": name,
                "forecast": forecasts[name],
                "weight": weights[name],
                "sigma": model_sigmas.get(name),
            }
            for name in RAW_MODELS
        ],
        "ensemble_price": ensemble_price,
        "current_price": current_price,
        "news": {
            "avg_sentiment_7d": news_sentiment,
            "adjustment": sentiment_adjustment,
        },
        "window_days": len(ordered),
        "horizon_days": horizon_days,
    }

    return PredictionResult(
        target_date=last_date + timedelta(days=horizon_days),
        horizon_days=horizon_days,
        current_price=current_price,
        sma_forecast=sma_forecast,
        linreg_forecast=linreg_forecast,
        ema_forecast=ema_forecast,
        ensemble_price=ensemble_price,
        sigma_ens=sigma_ens,
        interval_low=interval_low,
        interval_high=interval_high,
        sentiment_adjustment=sentiment_adjustment,
        predicted_price=predicted_price,
        direction=direction,
        confidence=final_confidence,
        risk_level=risk_level,
        risk_reason=risk_reason,
        volatility=volatility,
        disagreement_ratio=disagreement,
        factors=factors,
    )
