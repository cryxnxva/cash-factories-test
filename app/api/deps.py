"""FastAPI dependencies shared by all routers."""

from fastapi import Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database import get_db
from app.models.coin import Coin


def require_coin(session: Session, symbol: str) -> Coin:
    """Shared coin resolver: single source of the 404 error contract."""
    coin = session.scalar(select(Coin).where(Coin.symbol == symbol.upper()))
    if coin is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"coin {symbol.upper()!r} is not tracked",
        )
    return coin


def get_coin_by_symbol(symbol: str, session: Session = Depends(get_db)) -> Coin:
    """Resolve a tracked coin by symbol or answer 404."""
    return require_coin(session, symbol)
