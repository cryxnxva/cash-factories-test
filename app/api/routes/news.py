"""Recent scored news endpoint."""

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.database import get_db
from app.repositories.news_repo import recent_news
from app.schemas.api import NewsOut

router = APIRouter(prefix="/api", tags=["news"])


@router.get("/news", response_model=list[NewsOut],
            summary="Fresh headlines with lexicon sentiment")
def news(
    limit: int = Query(default=50, ge=1, le=200),
    session: Session = Depends(get_db),
) -> list[NewsOut]:
    return [
        NewsOut(
            title=item.title,
            url=item.url,
            published_at=item.published_at,
            sentiment_score=float(item.sentiment_score),
        )
        for item in recent_news(session, days=7, limit=limit)
    ]
