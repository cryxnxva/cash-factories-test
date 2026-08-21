import respx

from app.services.rss_reader import fetch_news

FEED_URL = "https://www.coindesk.com/arc/outboundfeeds/rss/"
DEAD_FEED_URL = "https://cointelegraph.com/rss"

RSS_XML = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel>
<item>
  <title>Bitcoin surges past resistance</title>
  <link>https://example.com/btc-1</link>
  <pubDate>Wed, 19 Aug 2026 10:00:00 GMT</pubDate>
</item>
<item>
  <title>No link here</title>
  <pubDate>Wed, 19 Aug 2026 10:05:00 GMT</pubDate>
</item>
<item>
  <title>Ethereum upgrade ships</title>
  <link>https://example.com/eth-1</link>
  <pubDate>Wed, 19 Aug 2026 11:30:00 GMT</pubDate>
</item>
</channel></rss>
"""


@respx.mock
def test_fetch_news_parses_entries_and_skips_malformed():
    respx.get(FEED_URL).respond(content=RSS_XML)
    respx.get(DEAD_FEED_URL).respond(status_code=503)

    items = fetch_news([FEED_URL, DEAD_FEED_URL])

    # dead feed is isolated, entry without link is skipped
    assert [item.url for item in items] == ["https://example.com/btc-1", "https://example.com/eth-1"]
    assert items[0].published_at.year == 2026
    assert items[0].published_at.utcoffset() is not None


@respx.mock
def test_fetch_news_returns_empty_list_when_all_feeds_fail():
    respx.get(FEED_URL).respond(status_code=500)
    respx.get(DEAD_FEED_URL).respond(status_code=500)

    assert fetch_news([FEED_URL, DEAD_FEED_URL]) == []
