from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
import sqlalchemy
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

import app.main as main_module
from app.database import get_db
from app.main import app
from app.models.dto import PricePoint, ScoredNews
from app.repositories.accuracy_repo import upsert_metrics
from app.repositories.news_repo import insert_news_if_new
from app.repositories.price_repo import upsert_prices
from app.services.backfill import seed_static_data


@pytest.fixture
def client(engine, monkeypatch):
    """TestClient bound to a throwaway DB; scheduler stubbed out entirely."""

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
        yield test_client
    app.dependency_overrides.clear()


def _session(engine):
    return sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)()


def _seed_static(engine) -> dict:
    session = _session(engine)
    try:
        static = seed_static_data(session)
        session.commit()
        return static
    finally:
        session.close()


def _seed_candles(engine, days: int = 60):
    static = _seed_static(engine)
    session = _session(engine)
    try:
        today = datetime.now(tz=UTC).date()
        points = [
            PricePoint(
                captured_at=today - timedelta(days=days - 1 - i),
                price=Decimal(str(100 + i)),
                volume_24h=Decimal("1000"),
                market_cap=None,
            )
            for i in range(days)
        ]
        inserted = upsert_prices(session, static["coins"]["BTC"], static["source_id"], points)
        session.commit()
        return static, inserted
    finally:
        session.close()


# --- health ---


def test_health_ok(client):
    test_client = client
    response = test_client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_health_reports_503_when_db_unreachable(engine, monkeypatch):
    broken = sqlalchemy.create_engine("sqlite:////nonexistent-dir/db.sqlite3")

    def broken_get_db():
        session = sessionmaker(bind=broken)()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_db] = broken_get_db
    try:
        test_client = TestClient(app)
        response = test_client.get("/health")
        assert response.status_code == 503
        assert response.json() == {"status": "unhealthy"}
    finally:
        app.dependency_overrides.clear()
        broken.dispose()


# --- coins ---


def test_list_coins_includes_last_price(client, engine):
    test_client = client
    assert test_client.get("/api/coins").json() == []

    _seed_candles(engine)

    coins = test_client.get("/api/coins").json()
    btc = next(c for c in coins if c["symbol"] == "BTC")
    assert btc["last_price"] == pytest.approx(159.0)  # ramp closes at 100+59
    assert btc["latest_direction"] is None  # no predictions yet


def test_prices_endpoint_respects_days_window(client, engine):
    test_client = client
    _seed_candles(engine, days=30)

    rows = test_client.get("/api/coins/BTC/prices", params={"days": 10}).json()

    assert len(rows) == 10
    assert rows[0]["captured_at"] < rows[-1]["captured_at"]  # ascending for charts
    assert rows[-1]["price"] == pytest.approx(129.0)


def test_unknown_coin_answers_404(client):
    test_client = client
    response = test_client.get("/api/coins/DOGE/prices")
    assert response.status_code == 404
    assert "DOGE" in response.json()["detail"]


# --- predictions ---


def test_predictions_history_and_latest(client, engine):
    test_client = client
    _seed_candles(engine)

    assert test_client.get("/api/coins/BTC/predictions").json() == []
    latest = test_client.get("/api/coins/BTC/latest")
    assert latest.status_code == 404


def test_post_predict_generates_card_with_full_traceability(client, engine):
    test_client = client
    _seed_candles(engine)

    response = test_client.post("/api/coins/BTC/predict")

    assert response.status_code == 201
    body = response.json()
    assert body["coin_symbol"] == "BTC"
    assert body["status"] == "pending"
    assert body["direction"] in ("up", "down", "flat")
    assert len(body["factors"]["models"]) == 3
    assert sum(m["weight"] for m in body["factors"]["models"]) == pytest.approx(1.0)
    assert body["interval_low"] < body["predicted_price"] < body["interval_high"]
    assert body["summary"]  # template summary present without GLM key
    assert body["actual_price"] is None

    # persisted and visible through both read endpoints
    history = test_client.get("/api/coins/BTC/predictions").json()
    assert [p["id"] for p in history] == [body["id"]]
    assert test_client.get("/api/coins/BTC/latest").json()["id"] == body["id"]


def test_post_predict_without_history_conflicts(client, engine):
    test_client = client
    _seed_static(engine)

    response = test_client.post("/api/coins/BTC/predict")
    assert response.status_code == 409


# --- accuracy ---


def test_accuracy_endpoint_serializes_rows(client, engine):
    test_client = client
    static = _seed_static(engine)

    session = _session(engine)
    try:
        upsert_metrics(session, model_name="ensemble", coin_id=None,
                       mae=1.5, rmse=2.5, mape=1.1, interval_hit_rate=0.8, sample_size=30)
        upsert_metrics(session, model_name="sma", coin_id=static["coins"]["BTC"],
                       mae=3.0, rmse=4.0, mape=2.2, interval_hit_rate=0.6, sample_size=10)
        session.commit()
    finally:
        session.close()

    rows = test_client.get("/api/accuracy").json()
    assert len(rows) == 2
    global_row = next(r for r in rows if r["coin_symbol"] is None)
    assert global_row["model_name"] == "ensemble"
    assert global_row["sample_size"] == 30

    filtered = test_client.get("/api/accuracy", params={"coin": "BTC"}).json()
    assert [r["model_name"] for r in filtered] == ["sma"]
    assert filtered[0]["coin_symbol"] == "BTC"

    missing = test_client.get("/api/accuracy", params={"coin": "DOGE"})
    assert missing.status_code == 404


# --- news ---


def test_news_endpoint_returns_newest_first_with_limit(client, engine):
    test_client = client
    static = _seed_static(engine)
    now = datetime.now(tz=UTC)

    session = _session(engine)
    try:
        insert_news_if_new(session, static["news_source_id"], [
            ScoredNews(title="old news", url="https://e.com/old",
                       published_at=now - timedelta(hours=5), sentiment_score=-0.2),
            ScoredNews(title="new news", url="https://e.com/new",
                       published_at=now - timedelta(hours=1), sentiment_score=0.4),
            ScoredNews(title="mid news", url="https://e.com/mid",
                       published_at=now - timedelta(hours=3), sentiment_score=0.0),
        ])
        session.commit()
    finally:
        session.close()

    rows = test_client.get("/api/news", params={"limit": 2}).json()
    assert [r["title"] for r in rows] == ["new news", "mid news"]
    assert rows[0]["sentiment_score"] == pytest.approx(0.4)


# --- openapi contract ---


def test_openapi_documents_every_endpoint(client):
    test_client = client
    schema = test_client.get("/openapi.json").json()
    paths = set(schema["paths"])
    assert {
        "/health",
        "/api/coins",
        "/api/coins/{symbol}/prices",
        "/api/coins/{symbol}/predictions",
        "/api/coins/{symbol}/predict",
        "/api/coins/{symbol}/latest",
        "/api/accuracy",
        "/api/news",
    } <= paths


def test_query_validation_rejects_out_of_range(client, engine):
    test_client = client
    _seed_static(engine)  # BTC must exist so validation, not 404, answers
    assert test_client.get("/api/coins/BTC/prices", params={"days": 0}).status_code == 422
    assert test_client.get("/api/news", params={"limit": 500}).status_code == 422
    assert (
        test_client.post("/api/coins/DOGE/predict").status_code == 404
    )  # unknown coin before any history check




