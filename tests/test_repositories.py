from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import func, select
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Session

import app.models
from app.models.dto import PricePoint
from app.models.prediction import Prediction
from app.repositories.accuracy_repo import get_sigmas, upsert_metrics
from app.repositories.common import build_insert_ignore
from app.repositories.news_repo import ScoredNews, insert_news_if_new, recent_news
from app.repositories.prediction_repo import add_prediction, get_pending_matured, list_for_coin
from app.repositories.price_repo import (
    get_last_date,
    get_last_n,
    get_price_for_date,
    upsert_prices,
)


def _utc_today() -> date:
    return datetime.now(tz=UTC).date()


def _now() -> datetime:
    return datetime.now(tz=UTC)


def _point(days_ago: int, price: str = "50000") -> PricePoint:
    return PricePoint(
        captured_at=_utc_today() - timedelta(days=days_ago),
        price=Decimal(price),
        volume_24h=Decimal("1000"),
        market_cap=None,
    )


def _prediction(coin_id: int, target_date: date, status: str = "pending") -> Prediction:
    factors: dict[str, Any] = {"models": [], "ensemble_price": "50000"}
    return Prediction(
        coin_id=coin_id,
        target_date=target_date,
        horizon_days=7,
        model_name="ensemble",
        predicted_price=Decimal("51000"),
        interval_low=Decimal("49000"),
        interval_high=Decimal("53000"),
        confidence=0.8,
        direction="up",
        sentiment_adjustment=0.0,
        risk_level="LOW",
        risk_reason="no triggers",
        factors=factors,
        status=status,
    )


def _metric(model: str, coin_id: int | None, rmse: float) -> dict:
    return {
        "model_name": model,
        "coin_id": coin_id,
        "mae": rmse / 2,
        "rmse": rmse,
        "mape": 1.0,
        "interval_hit_rate": 0.5,
    }


# --- dialect insert helper ---


def test_build_insert_ignore_rejects_unknown_dialect():
    with pytest.raises(RuntimeError, match="unsupported dialect"):
        build_insert_ignore(app.models.PriceHistory.__table__, "oracle")


def test_build_insert_ignore_pg_statement_has_conflict_clause():
    table = app.models.PriceHistory.__table__
    stmt = build_insert_ignore(table, "postgresql")
    compiled = str(stmt.compile(dialect=postgresql.dialect()))
    assert "ON CONFLICT DO NOTHING" in compiled


# --- price_repo ---


def test_upsert_prices_empty_input_is_noop(session: Session, seeded_ids):
    source_id, coin_id = seeded_ids
    assert upsert_prices(session, coin_id, source_id, []) == 0


def test_get_last_n_guards_non_positive_limit(session: Session, seeded_ids):
    _, coin_id = seeded_ids
    assert get_last_n(session, coin_id, 0) == []
    assert get_last_n(session, coin_id, -3) == []


def test_upsert_prices_is_idempotent(session: Session, seeded_ids):
    source_id, coin_id = seeded_ids
    batch = [_point(3), _point(2), _point(1)]

    assert upsert_prices(session, coin_id, source_id, batch) == 3
    assert upsert_prices(session, coin_id, source_id, batch) == 0

    total = session.scalar(select(func.count()).select_from(app.models.PriceHistory))
    assert total == 3


def test_upsert_prices_partial_overlap_inserts_only_new(session: Session, seeded_ids):
    source_id, coin_id = seeded_ids

    upsert_prices(session, coin_id, source_id, [_point(2), _point(1)])
    inserted = upsert_prices(session, coin_id, source_id, [_point(1), _point(0)])

    assert inserted == 1


def test_get_last_n_returns_newest_window_oldest_first(session: Session, seeded_ids):
    source_id, coin_id = seeded_ids
    upsert_prices(session, coin_id, source_id, [_point(d) for d in (5, 4, 3, 2, 1)])

    rows = get_last_n(session, coin_id, 3)

    assert [row.captured_at for row in rows] == [
        _utc_today() - timedelta(days=3),
        _utc_today() - timedelta(days=2),
        _utc_today() - timedelta(days=1),
    ]


def test_get_price_for_date_hit_and_miss(session: Session, seeded_ids):
    source_id, coin_id = seeded_ids
    upsert_prices(session, coin_id, source_id, [_point(1)])

    hit_day = _utc_today() - timedelta(days=1)
    assert get_price_for_date(session, coin_id, hit_day) is not None
    assert get_price_for_date(session, coin_id, _utc_today()) is None


def test_get_last_date_returns_newest_candle(session: Session, seeded_ids):
    source_id, coin_id = seeded_ids
    upsert_prices(session, coin_id, source_id, [_point(2), _point(1)])

    assert get_last_date(session, coin_id) == _utc_today() - timedelta(days=1)


# --- news_repo ---


def test_insert_news_empty_input_is_noop(session: Session, seeded_ids):
    source_id, _ = seeded_ids
    assert insert_news_if_new(session, source_id, []) == 0


def test_insert_news_handles_intra_batch_duplicates(session: Session, seeded_ids):
    source_id, _ = seeded_ids
    url = "https://example.com/dup"
    batch = [
        ScoredNews(title="first", url=url, published_at=_now(), sentiment_score=0.1),
        ScoredNews(title="second", url=url, published_at=_now(), sentiment_score=0.2),
    ]

    assert insert_news_if_new(session, source_id, batch) == 1

    total = session.scalar(select(func.count()).select_from(app.models.NewsItem))
    assert total == 1


def test_insert_news_is_idempotent_across_calls(session: Session, seeded_ids):
    # production sessions run with autoflush=False - the conflict-skipping
    # insert must not depend on pending state visibility
    source_id, _ = seeded_ids
    batch = [ScoredNews(title="A", url="https://e.com/a", published_at=_now(), sentiment_score=0.5)]

    assert insert_news_if_new(session, source_id, batch) == 1
    assert insert_news_if_new(session, source_id, batch) == 0


def test_insert_news_dedups_by_url(session: Session, seeded_ids):
    source_id, _ = seeded_ids
    url = "https://example.com/btc-1"
    first_batch = [
        ScoredNews(title="A", url=url, published_at=_now(), sentiment_score=0.5),
        ScoredNews(
            title="B", url="https://example.com/btc-2", published_at=_now(), sentiment_score=-0.1
        ),
    ]
    second_batch = [
        ScoredNews(title="A refetched", url=url, published_at=_now(), sentiment_score=0.9),
    ]

    assert insert_news_if_new(session, source_id, first_batch) == 2
    assert insert_news_if_new(session, source_id, second_batch) == 0


def test_recent_news_filters_by_window(session: Session, seeded_ids):
    source_id, _ = seeded_ids
    insert_news_if_new(
        session,
        source_id,
        [
            ScoredNews(
                title="fresh",
                url="https://e.com/f",
                published_at=_now() - timedelta(hours=2),
                sentiment_score=0.0,
            ),
            ScoredNews(
                title="stale",
                url="https://e.com/s",
                published_at=_now() - timedelta(days=8),
                sentiment_score=0.0,
            ),
        ],
    )

    titles = [item.title for item in recent_news(session, days=7)]

    assert titles == ["fresh"]


def test_recent_news_orders_newest_first(session: Session, seeded_ids):
    source_id, _ = seeded_ids
    insert_news_if_new(
        session,
        source_id,
        [
            ScoredNews(
                title="older",
                url="https://e.com/o",
                published_at=_now() - timedelta(hours=5),
                sentiment_score=0.0,
            ),
            ScoredNews(
                title="newer",
                url="https://e.com/n",
                published_at=_now() - timedelta(hours=1),
                sentiment_score=0.0,
            ),
        ],
    )

    titles = [item.title for item in recent_news(session, days=7)]

    assert titles == ["newer", "older"]


# --- prediction_repo ---


def test_pending_matured_requires_strictly_past_target(session: Session, seeded_ids):
    _, coin_id = seeded_ids
    today = _utc_today()
    add_prediction(session, _prediction(coin_id, today - timedelta(days=1)))
    add_prediction(session, _prediction(coin_id, today))
    add_prediction(session, _prediction(coin_id, today - timedelta(days=2), status="hit"))
    add_prediction(session, _prediction(coin_id, today + timedelta(days=1)))

    matured = get_pending_matured(session, today)

    assert [p.target_date for p in matured] == [today - timedelta(days=1)]


def test_list_for_coin_orders_newest_first_with_limit(session: Session, seeded_ids):
    _, coin_id = seeded_ids
    created = {}
    for days_ago in (3, 2, 1):
        prediction = _prediction(coin_id, _utc_today() + timedelta(days=7))
        prediction.created_at = _now() - timedelta(days=days_ago)
        add_prediction(session, prediction)
        created[days_ago] = prediction.id

    rows = list_for_coin(session, coin_id, limit=2)

    assert len(rows) == 2
    # exactly the two newest survive the limit
    assert [row.id for row in rows] == [created[1], created[2]]


# --- accuracy_repo ---


def test_accuracy_upsert_creates_then_updates_same_row(session: Session, seeded_ids):
    _, coin_id = seeded_ids
    first = upsert_metrics(session, **_metric("sma", coin_id, rmse=2), sample_size=10)
    second = upsert_metrics(session, **_metric("sma", coin_id, rmse=5), sample_size=20)

    assert first.id == second.id
    total = session.scalar(select(func.count()).select_from(app.models.AccuracyMetric))
    assert total == 1
    assert second.rmse == 5
    assert second.sample_size == 20


def test_accuracy_null_and_coin_rows_coexist(session: Session, seeded_ids):
    _, coin_id = seeded_ids
    upsert_metrics(session, **_metric("sma", None, rmse=1), sample_size=5)
    upsert_metrics(session, **_metric("sma", coin_id, rmse=2), sample_size=5)
    upsert_metrics(session, **_metric("sma", None, rmse=3), sample_size=5)

    rows = session.scalars(select(app.models.AccuracyMetric)).all()
    assert len(rows) == 2
    global_row = next(row for row in rows if row.coin_id is None)
    assert global_row.rmse == 3


def test_get_sigmas_falls_back_to_global(session: Session, seeded_ids):
    _, coin_id = seeded_ids
    upsert_metrics(session, **_metric("sma", None, rmse=11), sample_size=5)

    assert get_sigmas(session, coin_id) == {"sma": 11}
    assert get_sigmas(session, None) == {"sma": 11}


def test_get_sigmas_prefers_coin_rows_over_global(session: Session, seeded_ids):
    _, coin_id = seeded_ids
    upsert_metrics(session, **_metric("sma", None, rmse=11), sample_size=5)
    upsert_metrics(session, **_metric("sma", coin_id, rmse=22), sample_size=5)
    upsert_metrics(session, **_metric("ema", coin_id, rmse=33), sample_size=5)

    assert get_sigmas(session, coin_id) == {"sma": 22, "ema": 33}
