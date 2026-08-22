"""Deterministic lexicon sentiment scoring for news titles.

Chosen over an LLM on purpose: the score must be reproducible and traceable
("цифры сходятся"), and it works without any API key.
"""

import math
import re
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

_BULLISH = {
    "surge", "surges", "rally", "rallies", "soar", "soars", "gain", "gains",
    "adoption", "approve", "approves", "approval", "etf", "record", "high",
    "bullish", "upgrade", "upgrades", "breakout", "institutional", "inflow",
    "inflows", "jump", "jumps", "recover", "recovers", "partnership", "launch",
    "launches", "buy",
}
_BEARISH = {
    "crash", "crashes", "plunge", "plunges", "hack", "hacks", "hackers", "ban",
    "bans", "lawsuit", "sues", "dump", "loss", "losses", "exploit", "exploits",
    "bearish", "selloff", "sell", "sells", "liquidation", "liquidations",
    "fear", "warns", "warning", "fraud", "bankrupt", "delist", "delisting",
    "outflow", "outflows",
}

_WORD_RE = re.compile(r"[a-z]+")

_COIN_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("BTC", re.compile(r"\bbtc\b|\bbitcoin\b", re.IGNORECASE)),
    ("ETH", re.compile(r"\beth\b|\bethereum\b", re.IGNORECASE)),
    ("SOL", re.compile(r"\bsol\b|\bsolana\b", re.IGNORECASE)),
]


def _lexicon_weight(token: str) -> int:
    if token in _BULLISH:
        return 1
    if token in _BEARISH:
        return -1
    return 0


def score_title(title: str) -> float:
    """Sentiment of one headline in [-1, 1].

    Sum of matched lexicon weights normalized by sqrt(word count), so a single
    keyword in a long neutral headline moves the score only slightly.
    Hyphens are normalized to spaces so spec words like "sell-off" match.
    """
    tokens = _WORD_RE.findall(title.lower().replace("-", " "))
    if not tokens:
        return 0.0
    raw = sum(_lexicon_weight(token) for token in tokens)
    score = raw / math.sqrt(len(tokens))
    return max(-1.0, min(1.0, score))


def match_coin(title: str) -> str | None:
    """Coin symbol mentioned in the title ('BTC' | 'ETH' | 'SOL'), else None.

    Word-boundary patterns keep 'SOLID' from matching SOL or 'BitcoinCash'
    from matching BTC.
    """
    for symbol, pattern in _COIN_PATTERNS:
        if pattern.search(title):
            return symbol
    return None


def average_sentiment(
    items: Sequence[object], days: int = 7, now: datetime | None = None
) -> float | None:
    """Mean sentiment of items published within the trailing window.

    Items must expose .published_at and .sentiment_score (ORM NewsItem or
    ScoredNews DTO). Returns None when fewer than 3 items remain - below that
    the average is noise, and the predictor treats None as no adjustment.
    """
    if now is None:
        now = datetime.now(tz=UTC)
    cutoff = now - timedelta(days=days)
    scores = []
    for item in items:
        published = item.published_at
        # SQLite drops tzinfo on read (DateTime(timezone=True)); naive values
        # are UTC by convention - normalize or the >= comparison raises TypeError
        if published.tzinfo is None:
            published = published.replace(tzinfo=UTC)
        if published >= cutoff:
            scores.append(item.sentiment_score)
    if len(scores) < 3:
        return None
    return sum(scores) / len(scores)
