"""RSS news collector - the only module allowed to fetch external feeds.

Fetching goes through httpx with an explicit timeout; feedparser only parses
the payload bytes. Per-feed failures (network or parse) are logged and skipped
so one dead feed never blocks the others.
"""

import calendar
from dataclasses import dataclass
from datetime import UTC, datetime

import feedparser
import httpx
from loguru import logger

from app.config import get_settings

_TIMEOUT_SECONDS = 20.0


@dataclass(frozen=True, slots=True)
class RawNewsItem:
    title: str
    url: str
    published_at: datetime


def _parse_published(entry) -> datetime | None:  # noqa: ANN001 - feedparser entry object
    raw = entry.get("published_parsed") or entry.get("updated_parsed")
    if raw is None:
        return None
    return datetime.fromtimestamp(calendar.timegm(raw), tz=UTC)


def _parse_feed(content: bytes, feed_url: str) -> list[RawNewsItem]:
    parsed = feedparser.parse(content)
    if parsed.bozo:
        # bozo with entries is usually a recoverable glitch; log and keep going
        logger.warning(
            "rss {}: feed flagged bozo: {}",
            feed_url,
            getattr(parsed, "bozo_exception", "unknown"),
        )
    items: list[RawNewsItem] = []
    for entry in parsed.entries:
        title = entry.get("title")
        link = entry.get("link")
        published_at = _parse_published(entry)
        if not title or not link or published_at is None:
            logger.warning("rss {}: skipping malformed entry {!r}", feed_url, link or title)
            continue
        items.append(RawNewsItem(title=title, url=link, published_at=published_at))
    return items


def fetch_news(feeds: list[str] | None = None) -> list[RawNewsItem]:
    """Collect entries from all feeds; one dead feed never blocks the others."""
    if feeds is None:
        feeds = get_settings().rss_feed_list

    items: list[RawNewsItem] = []
    for feed_url in feeds:
        try:
            response = httpx.get(
                feed_url,
                timeout=_TIMEOUT_SECONDS,
                headers={"User-Agent": "FutureOracle/0.1"},
                follow_redirects=True,
            )
            response.raise_for_status()
        except httpx.HTTPError as exc:
            logger.error("rss fetch failed url={} error={}", feed_url, exc)
            continue
        try:
            items.extend(_parse_feed(response.content, feed_url))
        except Exception:
            # hostile bytes must not kill collection from the remaining feeds
            logger.exception("rss parse failed url={}", feed_url)
            continue

    return items
