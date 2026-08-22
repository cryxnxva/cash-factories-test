from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

import app.main as main_module
from app.database import get_db
from app.main import app
from app.models.dto import PricePoint
from app.models.prediction import Prediction
from app.repositories.accuracy_repo import upsert_metrics
from app.repositories.news_repo import ScoredNews, insert_news_if_new
from app.repositories.prediction_repo import add_prediction
from app.repositories.price_repo import upsert_prices
from app.services.backfill import seed_static_data
from app.services.sentiment import score_title


@pytest.fixture
def web_client(engine, monkeypatch):
    class _StubScheduler:
        def get_jobs(self):
            return []

        def start(self):
            pass

        def shutdown(self, wait=False):
            pass

    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

    def override_get_db():
        session = factory()
        try:
            yield session
        finally:
            session.close()

    monkeypatch.setattr(main_module, "build_scheduler", lambda: _StubScheduler())
    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app) as test_client:
        yield test_client, engine
    app.dependency_overrides.clear()


def _seed_full(engine) -> None:
    """Static rows + 90-day ramp + one live-looking prediction + metrics."""
    session = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)()
    try:
        static = seed_static_data(session)
        coin_id = static["coins"]["BTC"]
        today = datetime.now(tz=UTC).date()
        upsert_prices(session, coin_id, static["source_id"], [
            PricePoint(
                captured_at=today - timedelta(days=89 - i),
                price=Decimal(str(100 + i)),
                volume_24h=Decimal("1000"),
                market_cap=None,
            )
            for i in range(90)
        ])

        factors = {
            "models": [
                {"name": "sma", "forecast": 185.0, "weight": 0.25, "sigma": 3.0},
                {"name": "linreg", "forecast": 196.5, "weight": 0.55, "sigma": 1.2},
                {"name": "ema", "forecast": 188.0, "weight": 0.20, "sigma": 4.0},
            ],
            "ensemble_price": 191.0,
            "current_price": 189.0,
            "news": {"avg_sentiment_7d": 0.12, "news_count_7d": 8, "adjustment": 0.0006},
            "window_days": 60,
            "horizon_days": 7,
        }
        prediction = Prediction(
            coin_id=coin_id,
            created_at=datetime.now(tz=UTC),
            target_date=today + timedelta(days=7),
            horizon_days=7,
            model_name="ensemble",
            predicted_price=Decimal("192.10"),
            interval_low=Decimal("188.00"),
            interval_high=Decimal("196.20"),
            confidence=0.83,
            direction="up",
            sentiment_adjustment=0.0006,
            risk_level="LOW",
            risk_reason="все индикаторы в норме",
            factors=factors,
            summary="Ансамбль прогнозирует умеренный рост на фоне позитивных новостей.",
        )
        add_prediction(session, prediction)
        upsert_metrics(session, model_name="ensemble", coin_id=coin_id,
                       mae=2.1, rmse=3.4, mape=1.2, interval_hit_rate=0.87, sample_size=30)
        insert_news_if_new(session, static["news_source_id"], [
            ScoredNews(
                title="Bitcoin surges past resistance on ETF inflows",
                url="https://example.com/btc-news",
                published_at=datetime.now(tz=UTC) - timedelta(hours=3),
                sentiment_score=score_title("Bitcoin surges past resistance on ETF inflows"),
            ),
        ])
        session.commit()
    finally:
        session.close()


def test_index_renders_empty_state(web_client):
    client, _ = web_client
    html = client.get("/").text
    assert "Монеты не найдены" in html


def test_index_renders_coin_cards_with_prediction(web_client):
    client, engine = web_client
    _seed_full(engine)

    html = client.get("/").text
    assert "BTC" in html
    assert "189.00" in html          # last ramp close
    assert "192.10" in html          # predicted price
    assert "рост" in html
    assert "83%" in html             # confidence


def test_coin_page_shows_card_sections(web_client):
    client, engine = web_client
    _seed_full(engine)

    html = client.get("/coins/BTC").text
    assert "Прогноз (7 дн.)" in html
    assert "192.10" in html and "188.00" in html and "196.20" in html
    assert "linreg" in html and "55%" in html   # dominant factor row
    assert "Bitcoin surges past resistance" in html
    assert "Попаданий в интервал" in html       # accuracy table
    assert "Не финансовая рекомендация" in html  # disclaimer per task rules


def test_coin_page_handles_missing_prediction(web_client):
    client, engine = web_client
    _seed_static_only(engine)

    html = client.get("/coins/BTC").text
    assert "Прогнозов ещё нет" in html
    assert "Факторы появятся вместе с прогнозом." in html


def test_unknown_coin_returns_404(web_client):
    client, _ = web_client
    assert client.get("/coins/DOGE").status_code == 404


def test_chart_payload_embeds_forecast_band(web_client):
    client, engine = web_client
    _seed_full(engine)

    html = client.get("/coins/BTC").text
    assert '"bandHigh"' in html and '"forecastPoint"' in html
    assert "196.2" in html  # band top visible to the chart script


def _seed_static_only(engine) -> None:
    session = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)()
    try:
        seed_static_data(session)
        session.commit()
    finally:
        session.close()

