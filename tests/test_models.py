from datetime import date, datetime
from decimal import Decimal

import pytest
from sqlalchemy import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

import app.models
from app.database import Base
from app.models.coin import Coin
from app.models.price_history import PriceHistory
from app.models.source import Source


def test_all_six_tables_registered():
    assert set(Base.metadata.tables) == {
        "sources",
        "coins",
        "price_history",
        "news_items",
        "predictions",
        "accuracy_metrics",
    }


def test_price_history_has_idempotency_unique_constraint():
    table = Base.metadata.tables["price_history"]
    constraint_columns = [
        [col.name for col in constraint.columns]
        for constraint in table.constraints
        if constraint.name == "uq_price_day_source"
    ]
    assert constraint_columns == [["coin_id", "source_id", "captured_at"]]


def test_accuracy_metrics_unique_constraint_columns():
    table = Base.metadata.tables["accuracy_metrics"]
    constraint_columns = [
        [col.name for col in constraint.columns]
        for constraint in table.constraints
        if constraint.name == "uq_accuracy_model_coin"
    ]
    assert constraint_columns == [["model_name", "coin_id"]]


def test_accuracy_metrics_null_coin_rows_coexist(session: Session):
    # SQL UNIQUE treats NULLs as distinct: global metrics (coin_id IS NULL)
    # intentionally allow one row per model_name, upserts must match NULL
    # explicitly instead of relying on the constraint
    session.add(app.models.AccuracyMetric(
        model_name="sma", coin_id=None,
        mae=1.0, rmse=2.0, mape=3.0, interval_hit_rate=0.8, sample_size=10,
    ))
    session.add(app.models.AccuracyMetric(
        model_name="sma", coin_id=None,
        mae=4.0, rmse=5.0, mape=6.0, interval_hit_rate=0.7, sample_size=20,
    ))
    session.flush()


def test_price_history_rejects_unknown_coin_fk(session: Session):
    source_id = session.scalar(
        insert(Source)
        .values(name="coingecko", type="price", url="https://api.coingecko.com")
        .returning(Source.id)
    )
    session.add(PriceHistory(
        coin_id=9999,
        source_id=source_id,
        captured_at=date(2026, 8, 20),
        price=Decimal("50000.00000000"),
        volume_24h=Decimal("1000000.00000000"),
    ))
    with pytest.raises(IntegrityError):
        session.flush()


def _seed_source_and_coin(session: Session) -> tuple[int, int]:
    source_id = session.scalar(
        insert(Source)
        .values(name="coingecko", type="price", url="https://api.coingecko.com")
        .returning(Source.id)
    )
    coin_id = session.scalar(
        insert(Coin)
        .values(symbol="BTC", name="Bitcoin", coingecko_id="bitcoin")
        .returning(Coin.id)
    )
    return source_id, coin_id


def test_price_history_duplicate_day_violates_unique_constraint(session: Session):
    source_id, coin_id = _seed_source_and_coin(session)

    row = {
        "coin_id": coin_id,
        "source_id": source_id,
        "captured_at": date(2026, 8, 20),
        "price": Decimal("50000.00000000"),
        "volume_24h": Decimal("1000000.00000000"),
    }
    session.add(PriceHistory(**row))
    session.flush()

    session.add(PriceHistory(**row))
    with pytest.raises(IntegrityError):
        session.flush()


def test_news_url_is_deduplicated(session: Session):
    source_id = session.scalar(
        insert(Source)
        .values(name="coindesk-rss", type="news", url="https://coindesk.com/rss")
        .returning(Source.id)
    )
    url = "https://coindesk.com/markets/2026/08/btc-surge"

    session.add(app.models.NewsItem(
        source_id=source_id,
        title="Bitcoin surges past resistance",
        url=url,
        published_at=datetime(2026, 8, 20, 12, 0),
        sentiment_score=0.5,
    ))
    session.flush()

    session.add(app.models.NewsItem(
        source_id=source_id,
        title="Same article refetched",
        url=url,
        published_at=datetime(2026, 8, 20, 13, 0),
        sentiment_score=-0.2,
    ))
    with pytest.raises(IntegrityError):
        session.flush()
