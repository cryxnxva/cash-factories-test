import httpx
import pytest
import respx
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import sessionmaker

import app.main as app_main_module
import app.models
from app.config import get_settings
from app.database import get_db
from app.jobs.scheduler import (
    build_scheduler,
    collect_news_job,
    collect_prices_job,
    evaluate_predictions_job,
    make_predictions_job,
)
from app.main import app
from app.models.accuracy_metric import AccuracyMetric
from app.models.dto import PricePoint
from app.models.news_item import NewsItem
from app.models.prediction import Prediction
from app.models.price_history import PriceHistory
from app.repositories.price_repo import upsert_prices
from app.services.backfill import seed_static_data
from app.services.predictor import Z_80
from tests.test_coingecko import MARKET_CHART_URL, QUERY_PARAMS
from tests.test_coingecko import _payload as coingecko_payload


@pytest.fixture
def job_factory(engine):
    return lambda: sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)()


@pytest.fixture(autouse=True)
def single_coin(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "coins", "BTC:bitcoin")
    monkeypatch.setattr(settings, "rss_feeds", "https://feed.example/rss")


RSS_XML = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel>
<item>
  <title>Bitcoin surges past resistance</title>
  <link>https://example.com/btc-1</link>
  <pubDate>Wed, 19 Aug 2026 10:00:00 GMT</pubDate>
</item>
<item>
  <title>Ethereum upgrade ships</title>
  <link>https://example.com/eth-1</link>
  <pubDate>Wed, 19 Aug 2026 11:30:00 GMT</pubDate>
</item>
</channel></rss>
"""


def _seed_candles(factory, days: int = 60):
    """Ramp of daily closes so predict() has a full training window."""
    from datetime import UTC, datetime, timedelta
    from decimal import Decimal

    session = factory()
    try:
        static = seed_static_data(session)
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
        upsert_prices(session, static["coins"]["BTC"], static["source_id"], points)
        session.commit()
    finally:
        session.close()


# --- build_scheduler ---


def _cron_hm(trigger) -> tuple[int, int]:  # noqa: ANN001 - APScheduler trigger
    fields = {field.name: str(field) for field in trigger.fields}
    return int(fields["hour"]), int(fields["minute"])


def test_build_scheduler_registers_four_jobs_with_expected_triggers():
    scheduler = build_scheduler()

    jobs = {job.id: job for job in scheduler.get_jobs()}
    assert set(jobs) == {
        "fetch_prices",
        "fetch_news",
        "make_predictions",
        "evaluate_predictions",
    }
    assert "cron" in str(jobs["fetch_prices"].trigger)
    assert "interval" in str(jobs["fetch_news"].trigger)
    assert "cron" in str(jobs["make_predictions"].trigger)
    assert "cron" in str(jobs["evaluate_predictions"].trigger)


def test_build_scheduler_schedule_order_is_load_bearing():
    """Prices must land before predictions; evaluation must follow them."""
    scheduler = build_scheduler()
    jobs = {job.id: job for job in scheduler.get_jobs()}

    prices_at = _cron_hm(jobs["fetch_prices"].trigger)
    predictions_at = _cron_hm(jobs["make_predictions"].trigger)
    evaluate_at = _cron_hm(jobs["evaluate_predictions"].trigger)

    assert prices_at == (0, 5)
    assert predictions_at == (0, 10)
    assert evaluate_at == (1, 10)
    assert prices_at < predictions_at < evaluate_at


# --- fetch_prices ---


@respx.mock
def test_fetch_prices_job_is_idempotent(job_factory):
    route = respx.get(MARKET_CHART_URL, params=QUERY_PARAMS).respond(json=coingecko_payload())

    def count_rows():
        with job_factory() as session:
            return session.scalar(select(func.count()).select_from(PriceHistory))

    collect_prices_job(session_factory=job_factory)
    first_count = count_rows()

    collect_prices_job(session_factory=job_factory)

    assert first_count == 2  # two closed days; today's partial candle dropped
    assert count_rows() == first_count
    assert route.call_count == 2


@respx.mock
def test_fetch_prices_job_survives_api_outage(job_factory):
    respx.get(MARKET_CHART_URL).mock(side_effect=[httpx.Response(503)] * 3)

    # outage must be logged and swallowed - the app stays alive
    collect_prices_job(session_factory=job_factory)

    with job_factory() as session:
        assert session.scalars(select(PriceHistory)).all() == []


# --- fetch_news ---


@respx.mock
def test_fetch_news_job_scores_and_dedups(job_factory):
    respx.get("https://feed.example/rss").respond(content=RSS_XML)

    collect_news_job(session_factory=job_factory)
    collect_news_job(session_factory=job_factory)

    with job_factory() as session:
        items = session.scalars(select(NewsItem)).all()
        assert len(items) == 2
        btc_item = next(item for item in items if "Bitcoin" in item.title)
        assert btc_item.sentiment_score > 0


# --- make_predictions ---


def test_make_predictions_job_creates_pending_row_with_traceability(job_factory):
    _seed_candles(job_factory)
    make_predictions_job(session_factory=job_factory)

    with job_factory() as session:
        prediction = session.scalars(select(Prediction)).one()
        assert prediction.status == "pending"
        assert prediction.model_name == "ensemble"
        assert prediction.summary_cached is None  # GLM key absent -> template
        assert len(prediction.factors["models"]) == 3
        assert prediction.factors["news"]["news_count_7d"] == 0
        assert "уверенность" in prediction.summary


def test_make_predictions_job_skips_when_history_short(job_factory):
    _seed_candles(job_factory, days=10)  # below TRAIN_WINDOW_DAYS

    make_predictions_job(session_factory=job_factory)

    with job_factory() as session:
        assert session.scalars(select(Prediction)).all() == []


def test_make_predictions_job_is_repeatable_per_schedule(job_factory):
    # a new forecast is a new fact: reruns append rows instead of crashing
    _seed_candles(job_factory)
    make_predictions_job(session_factory=job_factory)
    make_predictions_job(session_factory=job_factory)

    with job_factory() as session:
        total = session.scalar(select(func.count()).select_from(Prediction))
        assert total == 2


# --- evaluate ---


def test_evaluate_job_resolves_and_seeds_metrics(job_factory):
    from datetime import UTC, datetime, timedelta
    from decimal import Decimal

    session = job_factory()
    static = seed_static_data(session)
    yesterday = datetime.now(tz=UTC).date() - timedelta(days=1)
    yesterday_point = PricePoint(
        captured_at=yesterday,
        price=Decimal("100"),
        volume_24h=Decimal("1"),
        market_cap=None,
    )
    upsert_prices(session, static["coins"]["BTC"], static["source_id"], [yesterday_point])
    ensemble_price = 103.0
    sigma_ens = 5.0
    factors = {"models": [{"name": "sma", "forecast": 102.0, "weight": 1 / 3, "sigma": 20.0}]}
    session.add(Prediction(
        coin_id=static["coins"]["BTC"],
        created_at=datetime.now(tz=UTC) - timedelta(days=8),
        target_date=yesterday,
        horizon_days=7,
        model_name="ensemble",
        predicted_price=Decimal(str(ensemble_price)),
        interval_low=Decimal(str(ensemble_price - Z_80 * sigma_ens)),
        interval_high=Decimal(str(ensemble_price + Z_80 * sigma_ens)),
        confidence=0.8,
        direction="up",
        sentiment_adjustment=0.0,
        risk_level="LOW",
        risk_reason="test",
        factors=factors,
    ))
    session.commit()
    session.close()

    evaluate_predictions_job(session_factory=job_factory)

    with job_factory() as session:
        prediction = session.scalars(select(Prediction)).one()
        assert prediction.status == "hit"  # actual 100 inside [96.6, 109.4]
        assert prediction.actual_price == Decimal("100")

        names = {
            (m.model_name, m.coin_id is None)
            for m in session.scalars(select(AccuracyMetric)).all()
        }
        assert ("ensemble", False) in names and ("ensemble", True) in names
        assert ("sma", False) in names


# --- lifespan wiring ---


def test_app_lifespan_starts_and_stops_scheduler_cleanly(engine, monkeypatch):
    # stub the scheduler: the real one binds production SessionLocal and must
    # never run inside tests, while we still verify start/stop lifecycle.
    # "/" is now the dashboard, so the request also needs a sqlite session.
    started = []

    class _StubScheduler:
        def get_jobs(self):
            return []

        def start(self):
            started.append("start")

        def shutdown(self, wait=False):
            started.append("shutdown")

    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

    def override_get_db():
        session = factory()
        try:
            yield session
        finally:
            session.close()

    monkeypatch.setattr(app_main_module, "build_scheduler", lambda: _StubScheduler())
    app.dependency_overrides[get_db] = override_get_db
    try:
        with TestClient(app) as client:
            assert client.get("/").status_code == 200
            assert started == ["start"]
        assert started == ["start", "shutdown"]
    finally:
        app.dependency_overrides.clear()



