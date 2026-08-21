from collections.abc import Iterator

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import get_settings


class Base(DeclarativeBase):
    pass


engine = create_engine(get_settings().database_url, pool_pre_ping=True)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


def get_db() -> Iterator[Session]:
    """FastAPI dependency yielding a scoped session per request.

    Sessions are created with autoflush=False: pending adds are invisible to
    queries until an explicit flush() - repos must flush before count/select
    patterns that expect to see their own inserts.
    """
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
