from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.dto import ScoredNews
from app.models.news_item import NewsItem
from app.repositories.common import insert_ignore


def insert_news_if_new(session: Session, source_id: int, items: Sequence[ScoredNews]) -> int:
    """Insert feed entries deduplicated by URL; returns count of new rows.

    Conflict-skipping insert covers both DB duplicates and duplicates inside
    one batch (repeated links in a feed are routine), with no read-before-write.
    """
    if not items:
        return 0
    values = [
        {
            "source_id": source_id,
            "title": item.title,
            "url": item.url,
            "published_at": item.published_at,
            "sentiment_score": item.sentiment_score,
        }
        for item in items
    ]
    return insert_ignore(session, NewsItem.__table__, values)


def recent_news(session: Session, days: int = 7, limit: int | None = None) -> list[NewsItem]:
    """Entries published within the trailing window, newest first.

    Coin filtering happens in the sentiment service (keyword match on titles),
    so the repository stays storage-only. `limit` caps the result for API use.
    """
    cutoff = datetime.now(tz=UTC) - timedelta(days=days)
    query = (
        select(NewsItem)
        .where(NewsItem.published_at >= cutoff)
        .order_by(NewsItem.published_at.desc())
    )
    if limit is not None:
        if limit <= 0:
            return []
        query = query.limit(limit)
    return list(session.scalars(query).all())
