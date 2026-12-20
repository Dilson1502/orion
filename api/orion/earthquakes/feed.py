"""Download the USGS earthquake feed and keep it in memory for a short time."""

import asyncio
import json
import time
from typing import Any

import httpx
from opentelemetry.trace import StatusCode

from orion.earthquakes.geo import Earthquake
from orion.telemetry.instruments import Telemetry
from orion.telemetry.logs import logger


class FeedError(Exception):
    """Signal that the feed could not be used. `outcome` is the metric attribute for the reason."""

    def __init__(self, outcome: str, message: str) -> None:
        super().__init__(message)
        self.outcome = outcome


class EarthquakeFeed:
    """Serve the USGS feed from a cache, downloading it again once it expires."""

    def __init__(
        self, client: httpx.AsyncClient, url: str, ttl_seconds: float, telemetry: Telemetry
    ) -> None:
        self._client = client
        self._telemetry = telemetry
        self._url = url
        self._ttl = ttl_seconds
        self._lock = asyncio.Lock()
        self._earthquakes: list[Earthquake] = []
        self._fetched_at: float | None = None

    async def get(self) -> list[Earthquake]:
        """Return the cached feed, downloading it first if it is missing or expired.

        The lock is held while downloading, so simultaneous requests share one download.
        Failures are not cached: the next request tries again.

        Returns:
            Every earthquake in the feed.

        Raises:
            FeedError: The feed could not be downloaded or parsed.
        """
        # The span includes waiting for the lock, so a trace shows when a request was held up
        # by another one's download.
        with self._telemetry.tracer.start_as_current_span("feed.get") as span:
            async with self._lock:
                if self._fetched_at is not None and time.monotonic() - self._fetched_at < self._ttl:
                    self._telemetry.feed_cache_lookups.add(1, {"result": "hit"})
                    span.set_attribute("orion.feed.cache.result", "hit")
                    return self._earthquakes

                self._telemetry.feed_cache_lookups.add(1, {"result": "miss"})
                span.set_attribute("orion.feed.cache.result", "miss")
                self._earthquakes = await self._fetch()
                self._fetched_at = time.monotonic()
                return self._earthquakes

    async def _fetch(self) -> list[Earthquake]:
        """Download the feed once, recording how long it took and how it ended."""
        # A child span of feed.get, so it appears only on a cache miss. The failure is recorded
        # by hand below, with the original cause rather than our FeedError wrapper.
        with self._telemetry.tracer.start_as_current_span(
            "usgs.fetch", record_exception=False, set_status_on_exception=False
        ) as span:
            start = time.perf_counter()
            try:
                earthquakes = await self._download()
            except FeedError as error:
                self._telemetry.feed_fetches.add(1, {"outcome": error.outcome})
                span.set_attribute("orion.feed.outcome", error.outcome)
                span.record_exception(error.__cause__ or error)
                span.set_status(StatusCode.ERROR, error.outcome)
                # The detail goes in the log, not in an attribute, where it would be unbounded.
                # `outcome` is on both, with the same value, so the log can be found from the
                # chart.
                logger.warning(
                    "USGS feed %s: %r",
                    error.outcome,
                    error.__cause__,
                    extra={"outcome": error.outcome},
                )
                raise
            finally:
                self._telemetry.feed_fetch_duration.record(time.perf_counter() - start)
            self._telemetry.feed_fetches.add(1, {"outcome": "success"})
            span.set_attribute("orion.feed.outcome", "success")
            self._telemetry.feed_last_success.set(time.time())
            logger.info(
                "USGS feed downloaded: %d earthquakes",
                len(earthquakes),
                extra={"outcome": "success"},
            )
            return earthquakes

    async def _download(self) -> list[Earthquake]:
        """Download and parse the feed, turning every failure into a FeedError."""
        try:
            response = await self._client.get(self._url)
            response.raise_for_status()
            # The feed is several megabytes. Parsing it here would freeze every other request.
            return await asyncio.to_thread(parse_feed, response.content)
        except httpx.TimeoutException as error:
            raise FeedError("timeout", "The earthquake data provider timed out.") from error
        except httpx.HTTPStatusError as error:
            raise FeedError(
                "http_error", "The earthquake data provider returned an error."
            ) from error
        except httpx.RequestError as error:
            raise FeedError(
                "network_error", "Could not contact the earthquake data provider."
            ) from error
        except (ValueError, TypeError, KeyError, AttributeError) as error:
            raise FeedError(
                "invalid_data", "The earthquake data provider returned invalid data."
            ) from error


def parse_feed(content: bytes) -> list[Earthquake]:
    """Convert USGS GeoJSON to earthquakes, skipping incomplete entries.

    Args:
        content: The raw GeoJSON document.

    Returns:
        The complete earthquakes, in feed order.
    """
    parsed = (parse_feature(feature) for feature in json.loads(content)["features"])
    return [earthquake for earthquake in parsed if earthquake is not None]


def parse_feature(feature: dict[str, Any]) -> Earthquake | None:
    """Convert one GeoJSON feature to an earthquake.

    Args:
        feature: One entry of the feed's `features` list.

    Returns:
        The earthquake, or None if the entry lacks an ID, properties or coordinates.
    """
    properties = feature.get("properties")
    # GeoJSON order is longitude, latitude, depth.
    coordinates = (feature.get("geometry") or {}).get("coordinates") or []
    if not feature.get("id") or properties is None or len(coordinates) < 2:
        return None
    longitude, latitude = coordinates[:2]
    if longitude is None or latitude is None:
        return None
    return Earthquake(
        title=properties.get("title") or "Unknown earthquake",
        latitude=float(latitude),
        longitude=float(longitude),
        time=properties.get("time"),
    )
