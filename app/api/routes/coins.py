"""Coin, price-history and prediction endpoints.

Thin routers: validate input -> call repository/service -> return schema.
"""

from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import get_coin_by_symbol
from app.config import get_settings
from app.database import get_db
from app.models.coin import Coin
from app.models.prediction import Prediction
from app.repositories.prediction_repo import list_for_coin
from app.repositories.price_repo import get_last_n, get_recent_prices
from app.schemas.api import CoinWithPrice, PredictionOut, PricePointOut
from app.services.prediction_service import create_prediction_for_coin
from app.services.predictor import TRAIN_WINDOW_DAYS

router = APIRouter(prefix="/api/coins", tags=["coins"])


def _to_prediction_out(prediction: Prediction, symbol: str) -> PredictionOut:
    return PredictionOut(
        id=prediction.id,
        coin_symbol=symbol,
        created_at=prediction.created_at,
        target_date=prediction.target_date,
        horizon_days=prediction.horizon_days,
        predicted_price=float(prediction.predicted_price),
        interval_low=float(prediction.interval_low),
        interval_high=float(prediction.interval_high),
        confidence=float(prediction.confidence),
        direction=prediction.direction,
        sentiment_adjustment=float(prediction.sentiment_adjustment),
        risk_level=prediction.risk_level,
        risk_reason=prediction.risk_reason,
        factors=prediction.factors or {},
        summary=prediction.summary,
        status=prediction.status,
        actual_price=(
            float(prediction.actual_price) if prediction.actual_price is not None else None
        ),
    )


@router.get("", response_model=list[CoinWithPrice], summary="Tracked coins with latest prices")
def list_coins(session: Session = Depends(get_db)) -> list[CoinWithPrice]:
    # Known ceiling: two indexed queries per coin. Fine while COINS stays a
    # short config list; switch to window-function batching if that grows.
    coins = session.scalars(select(Coin).order_by(Coin.symbol)).all()
    result: list[CoinWithPrice] = []
    for coin in coins:
        last = get_last_n(session, coin.id, 1)
        latest = list_for_coin(session, coin.id, limit=1)
        result.append(CoinWithPrice(
            id=coin.id,
            symbol=coin.symbol,
            name=coin.name,
            last_price=float(last[0].price) if last else None,
            last_captured_at=last[0].captured_at if last else None,
            latest_direction=latest[0].direction if latest else None,
            latest_confidence=float(latest[0].confidence) if latest else None,
        ))
    return result


@router.get(
    "/{symbol}/prices",
    response_model=list[PricePointOut],
    summary="Daily price history",
)
def price_history(
    symbol: str,
    days: int = Query(default=90, ge=1, le=3650, description="trailing window size"),
    coin: Coin = Depends(get_coin_by_symbol),
    session: Session = Depends(get_db),
) -> list[PricePointOut]:
    rows = get_recent_prices(session, coin.id, days)
    return [
        PricePointOut(
            captured_at=row.captured_at,
            price=float(row.price),
            volume_24h=float(row.volume_24h),
            market_cap=float(row.market_cap) if row.market_cap is not None else None,
        )
        for row in rows
    ]


@router.get(
    "/{symbol}/predictions",
    response_model=list[PredictionOut],
    summary="Prediction history (newest first)",
)
def prediction_history(
    symbol: str,
    limit: int = Query(default=50, ge=1, le=200),
    coin: Coin = Depends(get_coin_by_symbol),
    session: Session = Depends(get_db),
) -> list[PredictionOut]:
    return [_to_prediction_out(p, coin.symbol) for p in list_for_coin(session, coin.id, limit)]


@router.get(
    "/{symbol}/latest",
    response_model=PredictionOut,
    summary="Most recent forecast for a coin",
)
def latest_prediction(
    symbol: str,
    coin: Coin = Depends(get_coin_by_symbol),
    session: Session = Depends(get_db),
) -> PredictionOut:
    rows = list_for_coin(session, coin.id, limit=1)
    if not rows:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"no predictions stored yet for {coin.symbol!r}",
        )
    return _to_prediction_out(rows[0], coin.symbol)


@router.post(
    "/{symbol}/predict",
    response_model=PredictionOut,
    status_code=status.HTTP_201_CREATED,
    summary="Generate a fresh forecast now",
    description="Runs the same ensemble code path as the scheduled 00:10 UTC job.",
)
def generate_prediction(
    symbol: str,
    coin: Coin = Depends(get_coin_by_symbol),
    session: Session = Depends(get_db),
) -> PredictionOut:
    settings = get_settings()
    prediction = create_prediction_for_coin(
        session,
        coin=coin,
        horizon_days=settings.prediction_horizon_days,
        now=datetime.now(tz=UTC),
    )
    if prediction is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"not enough history for {coin.symbol!r}: "
                   f"{TRAIN_WINDOW_DAYS} daily candles are required before forecasting",
        )
    session.commit()
    return _to_prediction_out(prediction, coin.symbol)


# re-exported for sibling modules that compose routers from this package's style
__all__ = ["router"]

