"""Run the API against fakes, and read its metrics. Shared by every test module."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager

import httpx
from fastapi.testclient import TestClient
from opentelemetry.sdk.logs.export import LogRecordExporter
from opentelemetry.sdk.trace.export import SpanExporter

from orion.config import Settings
from orion.main import create_app


def build_feature(
    name: str, latitude: float, longitude: float, time: int | None = 1_700_000_000_000
) -> dict:
    """Build one GeoJSON feature as USGS sends it."""
    return {
        "id": name,
        "properties": {"title": name, "time": time},
        "geometry": {"coordinates": [longitude, latitude, 5.0]},
    }


FEED = {
    "features": [
        build_feature("New York", 40.7128, -74.0060),
        build_feature("Lisbon", 38.7223, -9.1393),
        build_feature("Tokyo", 35.6762, 139.6503),
    ]
}


def serve_feed(request: httpx.Request) -> httpx.Response:
    """Answer like a healthy USGS."""
    return httpx.Response(200, json=FEED)


@contextmanager
def run_api(
    handler: Callable[[httpx.Request], httpx.Response] = serve_feed,
    ttl: float = 60,
    log_exporter: LogRecordExporter | None = None,
    span_exporter: SpanExporter | None = None,
    rate_limit: int = 1000,
) -> Iterator[TestClient]:
    """Run the API against a fake USGS, and yield a client to call it with.

    The rate limit is high unless a test lowers it, so other tests are never rejected. Tests can
    play different clients with an X-Forwarded-For header.
    """
    app = create_app(
        Settings(
            feed_url="http://usgs.test/feed",
            cache_ttl_seconds=ttl,
            rate_limit_requests=rate_limit,
            trust_forwarded_for=True,
        ),
        transport=httpx.MockTransport(handler),
        log_exporter=log_exporter,
        span_exporter=span_exporter,
    )

    @app.get("/boom/{item}")
    async def boom(item: str) -> None:
        raise RuntimeError(item)

    with TestClient(app, raise_server_exceptions=False) as client:
        yield client


def read_metric(client: TestClient, name: str, **labels: str) -> float:
    """Add up every series with this Prometheus name and at least these labels.

    Each app has its own registry, so every test starts from zero.
    """
    return sum(
        series.value
        for metric in client.app.state.registry.collect()
        for series in metric.samples
        if series.name == name and labels.items() <= series.labels.items()
    )
