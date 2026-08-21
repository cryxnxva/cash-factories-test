import re
from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application configuration loaded from environment variables.

    Supported variables and their defaults mirror .env.example. Keeping defaults
    here lets the app boot in tests without a .env file while production values
    always come from the environment (12-factor).
    """

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    database_url: str = "postgresql+psycopg2://postgres:postgres@localhost:5432/future_oracle"
    coins: str = "BTC:bitcoin,ETH:ethereum,SOL:solana"
    glm_api_key: str | None = None
    rss_feeds: str = (
        "https://www.coindesk.com/arc/outboundfeeds/rss/,https://cointelegraph.com/rss"
    )
    coingecko_base_url: str = "https://api.coingecko.com/api/v3"
    backfill_days: int = 120
    prediction_horizon_days: int = 7
    log_level: str = "INFO"

    @property
    def tracked_coins(self) -> dict[str, str]:
        """Mapping of coin symbol to CoinGecko id, e.g. {"BTC": "bitcoin"}.

        Raises ValueError on malformed entries so a broken COINS value fails fast
        at startup instead of producing silently empty forecasts later.
        """
        result: dict[str, str] = {}
        for chunk in self.coins.split(","):
            entry = chunk.strip()
            if not entry:
                continue
            raw_symbol, separator, raw_id = entry.partition(":")
            symbol = raw_symbol.strip().upper()
            coingecko_id = raw_id.strip()
            if not separator or not symbol or not coingecko_id:
                raise ValueError(
                    f"Malformed COINS entry: {entry!r}, expected SYMBOL:coingecko_id format"
                )
            if not re.fullmatch(r"[a-z0-9-]+", coingecko_id):
                # id is interpolated into an API URL path; keep it path-safe
                raise ValueError(
                    f"Malformed COINS entry: {entry!r}, coingecko_id must match [a-z0-9-]+"
                )
            result[symbol] = coingecko_id
        if not result:
            raise ValueError("COINS produced no valid entries, at least one is required")
        return result

    @property
    def rss_feed_list(self) -> list[str]:
        feeds = [feed.strip() for feed in self.rss_feeds.split(",")]
        return [feed for feed in feeds if feed]


@lru_cache
def get_settings() -> Settings:
    return Settings()
