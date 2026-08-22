from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.services.sentiment import average_sentiment, match_coin, score_title


def _item(score: float, hours_ago: float = 0.0, now: datetime | None = None):
    return SimpleNamespace(
        published_at=(now or datetime.now(tz=UTC)) - timedelta(hours=hours_ago),
        sentiment_score=score,
    )


# --- score_title ---


def test_bullish_headline_scores_positive():
    assert score_title("Bitcoin surges to record high on ETF approval") > 0.3


def test_bearish_headline_scores_negative():
    assert score_title("Exchange hack triggers crash and liquidations") < -0.3


def test_neutral_headline_scores_zero():
    assert score_title("Bitcoin trades sideways in quiet session") == 0.0


def test_score_is_clamped_to_unit_interval():
    assert score_title("surge rally etf record high upgrade breakout") == 1.0
    assert score_title("crash hack ban lawsuit dump loss exploit fraud") == -1.0


def test_empty_or_symbolless_title_scores_zero():
    assert score_title("") == 0.0
    assert score_title("123 456 !!!") == 0.0


def test_scoring_is_case_insensitive():
    positive = score_title("Bitcoin SURGES")
    assert positive > 0
    assert positive == pytest.approx(score_title("bitcoin surges"))


# --- match_coin ---


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("BTC breaks resistance", "BTC"),
        ("Bitcoin ETF approved", "BTC"),
        ("Ethereum upgrade ships", "ETH"),
        ("ETH gas fees drop", "ETH"),
        ("Solana outage resolved", "SOL"),
        ("SOL rallies hard", "SOL"),
        ("SOLID principles have nothing to do with tokens", None),
        ("Dogecoin jumps on meme wave", None),
        ("Markets await fed decision", None),
    ],
)
def test_match_coin_word_boundaries(title, expected):
    assert match_coin(title) == expected


# --- average_sentiment ---


NOW = datetime(2026, 8, 21, 12, 0, tzinfo=UTC)


def test_fewer_than_three_items_returns_none():
    items = [_item(0.9, now=NOW), _item(0.8, now=NOW)]
    assert average_sentiment(items, days=7, now=NOW) is None


def test_average_over_trailing_window_only():
    items = [
        _item(0.6, hours_ago=1, now=NOW),
        _item(-0.6, hours_ago=2, now=NOW),
        _item(0.6, hours_ago=3, now=NOW),
        _item(0.99, hours_ago=24 * 8, now=NOW),  # outside the 7-day window
    ]
    assert average_sentiment(items, days=7, now=NOW) == pytest.approx(0.2)


def test_all_items_outside_window_returns_none():
    items = [_item(0.5, hours_ago=24 * 10, now=NOW) for _ in range(5)]
    assert average_sentiment(items, days=7, now=NOW) is None


def test_window_boundary_is_inclusive():
    exactly_seven_days = [
        _item(0.3, hours_ago=24 * 7, now=NOW),
        _item(0.3, hours_ago=24 * 7, now=NOW),
        _item(0.3, hours_ago=24 * 7, now=NOW),
    ]
    assert average_sentiment(exactly_seven_days, days=7, now=NOW) == pytest.approx(0.3)


def test_average_survives_naive_datetimes_from_sqlite(session, seeded_ids):
    # ORM round-trip on SQLite returns naive datetimes even for
    # DateTime(timezone=True) columns - the average must still work
    from datetime import datetime as dt

    from app.models.news_item import NewsItem

    session.add_all([
        NewsItem(source_id=seeded_ids[0], title=f"n{i}", url=f"https://e.com/{i}",
                 published_at=dt(2026, 8, 20 - i, 12, 0), sentiment_score=0.5)
        for i in range(3)
    ])
    session.flush()

    result = average_sentiment(
        session.query(NewsItem).all(), days=30,
        now=dt(2026, 8, 21, 12, 0, tzinfo=UTC),
    )
    assert result == pytest.approx(0.5)
