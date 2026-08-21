"""SQLAlchemy models. Importing this package registers all tables on Base.metadata."""

from app.models.accuracy_metric import AccuracyMetric
from app.models.coin import Coin
from app.models.news_item import NewsItem
from app.models.prediction import Prediction
from app.models.price_history import PriceHistory
from app.models.source import Source

__all__ = [
    "AccuracyMetric",
    "Coin",
    "NewsItem",
    "Prediction",
    "PriceHistory",
    "Source",
]
