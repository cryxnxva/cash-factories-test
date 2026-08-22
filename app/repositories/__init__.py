"""Data access layer.

Sessions are managed by the caller (service or FastAPI dependency); repository
functions never commit - transaction boundaries belong to the service layer.
Note: sessions run with autoflush=False, so flush() explicitly before queries
that must observe pending inserts.
"""

from app.repositories.accuracy_repo import get_metric, get_sigmas, upsert_metrics
from app.repositories.news_repo import insert_news_if_new, recent_news
from app.repositories.prediction_repo import (
    add_prediction,
    get_by_id,
    get_pending_matured,
    list_for_coin,
)
from app.repositories.price_repo import (
    get_history,
    get_last_date,
    get_last_n,
    get_price_for_date,
    upsert_prices,
)

__all__ = [
    "add_prediction",
    "get_by_id",
    "get_history",
    "get_last_date",
    "get_last_n",
    "get_metric",
    "get_pending_matured",
    "get_price_for_date",
    "get_sigmas",
    "insert_news_if_new",
    "list_for_coin",
    "recent_news",
    "upsert_metrics",
    "upsert_prices",
]
