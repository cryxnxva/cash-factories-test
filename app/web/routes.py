"""Server-rendered pages: coin list and prediction card."""

from datetime import UTC, datetime

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import require_coin
from app.database import get_db
from app.models.coin import Coin
from app.repositories.accuracy_repo import list_metrics
from app.repositories.news_repo import recent_news
from app.repositories.prediction_repo import list_for_coin
from app.repositories.price_repo import get_last_n, get_recent_prices
from app.services.sentiment import match_coin

router = APIRouter(tags=["web"])
templates = Jinja2Templates(directory="app/web/templates")


def _direction_badge(direction: str | None) -> str:
    return {"up": "success", "down": "danger"}.get(direction or "", "secondary")


@router.get("/", response_class=HTMLResponse, summary="Dashboard")
def index(request: Request, session: Session = Depends(get_db)) -> HTMLResponse:
    cards = []
    for coin in session.scalars(select(Coin).order_by(Coin.symbol)).all():
        last = get_last_n(session, coin.id, 1)
        latest = list_for_coin(session, coin.id, limit=1)
        cards.append({
            "coin": coin,
            "last_price": float(last[0].price) if last else None,
            "last_captured_at": last[0].captured_at if last else None,
            "prediction": latest[0] if latest else None,
        })
    return templates.TemplateResponse(request, "index.html", {"cards": cards})


@router.get("/coins/{symbol}", response_class=HTMLResponse, summary="Prediction card")
def coin_page(symbol: str, request: Request, session: Session = Depends(get_db)) -> HTMLResponse:
    coin = require_coin(session, symbol)

    history = get_recent_prices(session, coin.id, days=120)
    predictions = list_for_coin(session, coin.id, limit=1)
    prediction = predictions[0] if predictions else None

    news_items = [
        item for item in recent_news(session, days=7) if match_coin(item.title) == coin.symbol
    ][:10]

    metrics = list_metrics(session, coin_id=coin.id)

    chart = _chart_payload(history, prediction)
    factors = (prediction.factors if prediction else None) or {}
    max_weight = max(
        (entry.get("weight") or 0 for entry in factors.get("models", [])),
        default=0,
    )

    return templates.TemplateResponse(request, "coin.html", {
        "coin": coin,
        "prediction": prediction,
        "last_price": float(history[-1].price) if history else None,
        "news": news_items,
        "metrics": metrics,
        # rendered through |tojson in the template - safe inside <script>
        "chart_data": chart,
        "max_weight": max_weight,
        "generated_at": datetime.now(tz=UTC).strftime("%d.%m.%Y %H:%M UTC"),
    })


def _chart_payload(history, prediction) -> dict:
    """History series plus the forecast point with its 80% band as two
    null-padded datasets - Chart.js fills the area between them."""
    labels = [row.captured_at.isoformat() for row in history]
    prices = [float(row.price) for row in history]

    low = [None] * len(labels)
    high = [None] * len(labels)
    point = [None] * len(labels)
    if prediction is not None:
        target = prediction.target_date.isoformat()
        if labels and labels[-1] < target:
            labels.append(target)
            prices.append(float(prediction.predicted_price))
        low.append(float(prediction.interval_low))
        high.append(float(prediction.interval_high))
        point.append(float(prediction.predicted_price))

    return {
        "labels": labels,
        "prices": prices,
        "bandHigh": high,
        "bandLow": low,
        "forecastPoint": point,
        "hasForecast": prediction is not None,
    }

