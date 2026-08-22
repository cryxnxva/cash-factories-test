import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

import app.models  # noqa: F401 - register tables on Base.metadata
from app.database import Base
from app.models.coin import Coin
from app.models.source import Source


@event.listens_for(Engine, "connect")
def _enable_sqlite_foreign_keys(dbapi_connection, connection_record):
    # SQLite enforces foreign keys only when this pragma is set per connection;
    # without it FK violations would surface in prod (Postgres) but not in tests
    if type(dbapi_connection).__module__ == "sqlite3":
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()


@pytest.fixture
def engine():
    # StaticPool shares one connection across threads: FastAPI runs sync
    # endpoints in a threadpool, and plain in-memory sqlite gives every thread
    # its own empty database otherwise
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    yield engine
    engine.dispose()


@pytest.fixture
def session(engine):
    # mirrors production SessionLocal flags (app/database.py) so tests enforce
    # the real contract - e.g. queries not seeing pending inserts
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    db = factory()
    try:
        yield db
    finally:
        db.rollback()
        db.close()


@pytest.fixture
def seeded_ids(session: Session) -> tuple[int, int]:
    """(source_id, coin_id) for a coingecko price source and BTC."""
    source = Source(name="coingecko", type="price", url="https://api.coingecko.com")
    coin = Coin(symbol="BTC", name="Bitcoin", coingecko_id="bitcoin")
    session.add_all([source, coin])
    session.flush()
    return source.id, coin.id
