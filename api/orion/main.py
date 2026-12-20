"""Build the FastAPI application by wiring the packages together; it holds no logic."""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

import httpx
from fastapi import Depends, FastAPI
from opentelemetry.exporter.otlp.proto.http.log_exporter import OTLPLogExporter
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.logs.export import LogRecordExporter
from opentelemetry.sdk.trace.export import SpanExporter
from prometheus_client import CollectorRegistry

from orion.config import Settings
from orion.earthquakes import routes as earthquakes
from orion.earthquakes.feed import EarthquakeFeed
from orion.ratelimit import guard
from orion.ratelimit.limiter import FixedWindowLimiter
from orion.telemetry import routes as operations
from orion.telemetry.instruments import Telemetry, create_meter
from orion.telemetry.logs import send_logs
from orion.telemetry.middleware import TelemetryMiddleware
from orion.telemetry.tracing import create_tracer_provider


def create_app(
    settings: Settings | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    log_exporter: LogRecordExporter | None = None,
    span_exporter: SpanExporter | None = None,
) -> FastAPI:
    """Build the app. Tests pass a fake transport and exporters to stay off the network.

    Args:
        settings: The settings; read from the environment when omitted.
        transport: How to reach USGS; the real network when omitted.
        log_exporter: Where to send logs; Loki at `settings.logs_url` when omitted.
        span_exporter: Where to send spans; Tempo at `settings.traces_url` when omitted.

    Returns:
        The app, ready for uvicorn or a test client.
    """
    settings = settings or Settings.load_from_env()
    if log_exporter is None and settings.logs_url:
        log_exporter = OTLPLogExporter(endpoint=settings.logs_url)
    if span_exporter is None and settings.traces_url:
        span_exporter = OTLPSpanExporter(endpoint=settings.traces_url)
    tracer_provider = create_tracer_provider(span_exporter)
    limiter = FixedWindowLimiter(settings.rate_limit_requests, settings.rate_limit_window_seconds)
    registry = CollectorRegistry()
    telemetry = Telemetry(
        create_meter(registry),
        tracer_provider.get_tracer("orion.api"),
        count_limited_clients=limiter.count_limited_clients,
    )

    @asynccontextmanager
    async def run_lifespan(app: FastAPI) -> AsyncGenerator[None]:
        """Open the USGS client and start sending logs; close both on shutdown."""
        client = httpx.AsyncClient(timeout=settings.http_timeout_seconds, transport=transport)
        with send_logs(log_exporter):
            async with client:
                app.state.feed = EarthquakeFeed(
                    client, settings.feed_url, settings.cache_ttl_seconds, telemetry
                )
                yield
        tracer_provider.shutdown()  # sends whatever spans are still waiting

    app = FastAPI(
        title="Orion Earthquake API",
        description="Finds recent earthquakes near a point, using the USGS GeoJSON feed.",
        version="1.0.0",
        lifespan=run_lifespan,
        # TelemetryMiddleware measures requests instead; see its docstring.
        telemetry={"metrics": False},
    )
    # Routes and dependencies find their collaborators here, instead of in global variables.
    app.state.registry = registry
    app.state.telemetry = telemetry
    app.state.limiter = limiter
    app.add_middleware(
        TelemetryMiddleware,
        telemetry=telemetry,
        trust_forwarded_for=settings.trust_forwarded_for,
    )
    app.include_router(operations.router)
    # The limit is attached here, so the earthquake routes need not know that it exists.
    app.include_router(
        earthquakes.router,
        dependencies=[Depends(guard.enforce_rate_limit)],
        responses=guard.RESPONSES,
    )
    return app


app = create_app()
