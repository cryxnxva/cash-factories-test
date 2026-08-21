"""Retrospective self-check: compare matured predictions with actual prices.

This is the loop that lets the system know it was wrong: statuses flip from
pending to hit/miss, then metrics are recomputed so the next ensemble runs on
fresh inverse-variance weights.
"""

import math
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.coin import Coin
from app.models.prediction import Prediction
from app.repositories.accuracy_repo import upsert_metrics
from app.repositories.prediction_repo import get_pending_matured
from app.repositories.price_repo import get_price_for_date
from app.services.predictor import RAW_MODELS, Z_80

ENSEMBLE = "ensemble"
_EVALUATED_STATUSES = ("hit", "miss")


def evaluate_matured(session: Session) -> int:
    """Resolve pending predictions whose target day has fully closed.

    A prediction without a stored candle stays pending until the next run.
    Returns how many rows were resolved.
    """
    today = datetime.now(tz=UTC).date()
    evaluated = 0
    for prediction in get_pending_matured(session, today):
        actual_row = get_price_for_date(session, prediction.coin_id, prediction.target_date)
        if actual_row is None:
            continue
        actual = actual_row.price
        prediction.actual_price = actual
        prediction.evaluated_at = datetime.now(tz=UTC)
        prediction.status = (
            "hit" if prediction.interval_low <= actual <= prediction.interval_high else "miss"
        )
        evaluated += 1
    session.flush()
    return evaluated


def _error_stats(pairs: list[tuple[float, float]], hits: list[bool | None]) -> dict:
    """MAE/RMSE/MAPE/hit-rate over (forecast, actual) pairs.

    Raw models have no stored interval; their hit-rate is the share of errors
    inside the 80% band built from the sigma recorded at forecast time - i.e.
    coverage of exactly the claim the system made back then.
    """
    n = len(pairs)
    abs_errors = [abs(f - a) for f, a in pairs]
    mae = sum(abs_errors) / n
    rmse = math.sqrt(sum(e * e for e in abs_errors) / n)

    nonzero = [(f, a) for f, a in pairs if a != 0]
    mape = (
        sum(abs(f - a) / abs(a) for f, a in nonzero) / len(nonzero) * 100.0
        if nonzero
        else 0.0
    )

    rated = [h for h in hits if h is not None]
    if rated:
        hit_rate = sum(1 for h in rated if h) / len(rated)
    else:
        hit_rate = sum(1 for e in abs_errors if e <= Z_80 * rmse) / n

    return {
        "mae": mae,
        "rmse": rmse,
        "mape": mape,
        "interval_hit_rate": hit_rate,
        "sample_size": n,
    }


def _aggregate(rows: list[Prediction]) -> dict[str, dict]:
    """Split evaluated predictions into per-model error samples."""
    ensemble_pairs: list[tuple[float, float]] = []
    ensemble_hits: list[bool] = []
    per_model: dict[str, dict[str, list]] = {
        name: {"pairs": [], "hits": []} for name in RAW_MODELS
    }

    for row in rows:
        actual = float(row.actual_price)
        ensemble_pairs.append((float(row.predicted_price), actual))
        ensemble_hits.append(row.status == "hit")
        for entry in (row.factors or {}).get("models", []):
            name = entry.get("name")
            if name not in per_model or entry.get("forecast") is None:
                continue
            error = abs(float(entry["forecast"]) - actual)
            per_model[name]["pairs"].append((float(entry["forecast"]), actual))
            sigma = entry.get("sigma")
            per_model[name]["hits"].append(error <= Z_80 * float(sigma) if sigma else None)

    result = {ENSEMBLE: _error_stats(ensemble_pairs, ensemble_hits)}
    for name, data in per_model.items():
        if data["pairs"]:
            result[name] = _error_stats(data["pairs"], data["hits"])
    return result


def recompute_metrics(session: Session) -> None:
    """Rebuild accuracy_metrics from every evaluated prediction.

    Writes per-coin rows (used for that coin's next weights) plus a global
    rollup (coin_id=None, the fallback for freshly tracked coins).

    Note on what is measured: ensemble error stats (MAE/RMSE/MAPE) use the
    PUBLISHED predicted_price (sentiment-adjusted), while hit-rate coverage
    uses the interval centered on the raw ensemble price - both per spec.
    """
    coins = session.scalars(select(Coin)).all()
    for coin in coins:
        rows = session.scalars(
            select(Prediction).where(
                Prediction.coin_id == coin.id,
                Prediction.status.in_(_EVALUATED_STATUSES),
            )
        ).all()
        if not rows:
            continue
        for model_name, stats in _aggregate(rows).items():
            upsert_metrics(session, model_name=model_name, coin_id=coin.id, **stats)

    all_rows = session.scalars(
        select(Prediction).where(Prediction.status.in_(_EVALUATED_STATUSES))
    ).all()
    if all_rows:
        for model_name, stats in _aggregate(all_rows).items():
            upsert_metrics(session, model_name=model_name, coin_id=None, **stats)
    session.flush()
