import pytest

from app.config import Settings, get_settings


def test_tracked_coins_parses_default_list():
    settings = Settings(coins="BTC:bitcoin,ETH:ethereum,SOL:solana")
    assert settings.tracked_coins == {"BTC": "bitcoin", "ETH": "ethereum", "SOL": "solana"}


def test_tracked_coins_uppercases_symbols():
    settings = Settings(coins="btc:bitcoin")
    assert settings.tracked_coins == {"BTC": "bitcoin"}


def test_tracked_coins_rejects_entry_without_separator():
    settings = Settings(coins="BTCbitcoin")
    with pytest.raises(ValueError, match="Malformed COINS entry"):
        _ = settings.tracked_coins


def test_tracked_coins_strips_whitespace_around_parts():
    settings = Settings(coins="BTC : bitcoin , ETH:ethereum")
    assert settings.tracked_coins == {"BTC": "bitcoin", "ETH": "ethereum"}


def test_tracked_coins_rejects_empty_value():
    settings = Settings(coins="")
    with pytest.raises(ValueError, match="no valid entries"):
        _ = settings.tracked_coins


def test_tracked_coins_rejects_only_separators():
    settings = Settings(coins=", , ,")
    with pytest.raises(ValueError, match="no valid entries"):
        _ = settings.tracked_coins


def test_rss_feed_list_splits_and_skips_empty_items():
    settings = Settings(rss_feeds="https://a.example/rss, , https://b.example/rss,")
    assert settings.rss_feed_list == ["https://a.example/rss", "https://b.example/rss"]


def test_get_settings_returns_cached_instance():
    assert get_settings() is get_settings()
