"""Backtest accuracy metrics endpoint."""

from typing import Literal

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import require_coin
from app.database import get_db
from app.models.coin import Coin
from app.repositories.accuracy_repo import list_metrics
from app.schemas.api import AccuracyRowOut

router = APIRouter(prefix="/api", tags=["accuracy"])

ModelName = Literal["sma", "linreg", "ema", "ensemble"]


def _row_out(row, symbol: str | None) -> AccuracyRowOut:  # noqa: ANN001 - ORM row
    return AccuracyRowOut(
        model_name=row.model_name,
        coin_symbol=symbol,
        mae=row.mae,
        rmse=row.rmse,
        mape=row.mape,
        interval_hit_rate=row.interval_hit_rate,
        sample_size=row.sample_size,
        calculated_at=row.calculated_at,
    )


@router.get(
    "/accuracy",
    response_model=list[AccuracyRowOut],
    summary="Model quality metrics from the rolling evaluation",
    description=("MAE/RMSE/MAPE and 80%-interval hit rate per model. "
                 "Rows with coin_symbol=null aggregate every tracked coin."),
)
def accuracy(
    session: Session = Depends(get_db),
    coin: str | None = Query(default=None, description="filter by e.g. BTC"),
    model_name: ModelName | None = Query(default=None),
) -> list[AccuracyRowOut]:
    coin_row: Coin | None = None
    if coin is not None:
        coin_row = require_coin(session, coin)

    scope = coin_row.id if coin_row is not None else ...
    rows = list_metrics(session, coin_id=scope, model_name=model_name)

    if coin_row is not None:
        return [_row_out(row, coin_row.symbol) for row in rows]
    symbols = {c.id: c.symbol for c in session.scalars(select(Coin)).all()}
    return [
        _row_out(row, symbols.get(row.coin_id))  # None stays None for global rollups
        for row in rows
    ]
