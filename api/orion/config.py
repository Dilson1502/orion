"""Read the settings from environment variables, with defaults that work as is."""

import os
from dataclasses import dataclass

DEFAULT_FEED_URL = "https://earthquake.usgs.gov/earthquakes/feed/v1.0/summary/all_month.geojson"


@dataclass(frozen=True)
class Settings:
    feed_url: str = DEFAULT_FEED_URL
    cache_ttl_seconds: float = 60.0
    http_timeout_seconds: float = 10.0
    logs_url: str | None = None  # where to send logs; None keeps them on the console only
    traces_url: str | None = None  # where to send traces; None records them but sends nothing
    # Each client IP may make this many requests to /earthquakes/near-me per window.
    rate_limit_requests: int = 3
    rate_limit_window_seconds: float = 300.0
    # Behind a proxy every request comes from the proxy's address, and the real client is named
    # in X-Forwarded-For. Anyone can write that header, so trust it only behind a proxy you run:
    # otherwise a client could dodge the limit by claiming a new address on every request.
    trust_forwarded_for: bool = False

    @classmethod
    def load_from_env(cls) -> "Settings":
        """Read every setting from its environment variable, or keep the default.

        Returns:
            The settings.
        """
        return cls(
            feed_url=os.getenv("FEED_URL", cls.feed_url),
            cache_ttl_seconds=float(os.getenv("FEED_CACHE_TTL_SECONDS", cls.cache_ttl_seconds)),
            http_timeout_seconds=float(os.getenv("HTTP_TIMEOUT_SECONDS", cls.http_timeout_seconds)),
            logs_url=os.getenv("LOGS_URL") or None,
            traces_url=os.getenv("TRACES_URL") or None,
            rate_limit_requests=int(os.getenv("RATE_LIMIT_REQUESTS", cls.rate_limit_requests)),
            rate_limit_window_seconds=float(
                os.getenv("RATE_LIMIT_WINDOW_SECONDS", cls.rate_limit_window_seconds)
            ),
            trust_forwarded_for=os.getenv("TRUST_FORWARDED_FOR", "").lower() in ("1", "true"),
        )
