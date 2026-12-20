"""Define every metric instrument, and connect them to Prometheus.

How a measurement travels:

  instrument.add() / .record()   our code reports an event, with attributes describing it
  MeterProvider (the SDK)        keeps running totals in memory, one per attribute combination
  PrometheusMetricReader         translates the totals to Prometheus format when asked
  GET /metrics                   Prometheus asks every few seconds and stores the answer

Only `create_meter` knows that Prometheus exists. To send metrics elsewhere, change the reader
there; the instruments and the code that uses them stay the same.

Names are translated on the way: `http.server.request.duration` in seconds becomes
`http_server_request_duration_seconds`, and the attribute `http.route` becomes `http_route`.

The instrument types used here:
  Counter         only goes up (until a restart); you look at how fast it grows
  UpDownCounter   goes up and down by steps; you look at its current value
  Gauge           is set to a value directly; you look at its current value
  Histogram       sorts observations into buckets; you estimate percentiles from it
  ObservableGauge is not set by us: the SDK calls a function of ours at each scrape and reports
                  what it returns; for a value that already exists somewhere, such as a count
"""

from collections.abc import Callable, Iterable

from opentelemetry.exporter.prometheus import PrometheusMetricReader
from opentelemetry.metrics import CallbackOptions, Meter, Observation
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.resources import Resource
from opentelemetry.trace import Tracer
from prometheus_client import CollectorRegistry

# Cached requests take milliseconds, while a cache miss waits seconds for USGS. The buckets must
# cover both, because a percentile can only be as precise as the bucket it falls in.
LATENCY_BUCKETS = [0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 20]

FEED_OUTCOMES = ("success", "timeout", "network_error", "http_error", "invalid_data")
CACHE_RESULTS = ("hit", "miss")
RATE_LIMIT_DECISIONS = ("allowed", "rejected")


def create_meter(registry: CollectorRegistry) -> Meter:
    """Create a meter whose measurements a Prometheus registry can print.

    Args:
        registry: The registry that GET /metrics prints.

    Returns:
        The meter that creates every instrument.
    """
    provider = MeterProvider(
        # We have a single meter, so labels naming it on every series would only add noise.
        metric_readers=[PrometheusMetricReader(registry=registry, scope_info_enabled=False)],
        # The resource says who is reporting. It is exported once, as `target_info`.
        resource=Resource.create({"service.name": "orion-api"}),
    )
    return provider.get_meter("orion.api")


class Telemetry:
    """Hold every instrument in the service, and the tracer that opens spans.

    The `http.server.*` names and attributes are OpenTelemetry's semantic conventions, so tools
    that know the standard understand them. Names starting with `orion.` are our own.
    """

    def __init__(
        self, meter: Meter, tracer: Tracer, count_limited_clients: Callable[[], int]
    ) -> None:
        """Create the instruments.

        Args:
            meter: Creates the metric instruments; see `create_meter`.
            tracer: Opens spans; see tracing.py.
            count_limited_clients: Returns how many clients are over the rate limit now.
        """
        self.tracer = tracer
        # There is no separate request counter: a histogram also counts its observations, which
        # Prometheus exposes as http_server_request_duration_seconds_count.
        self.request_duration = meter.create_histogram(
            "http.server.request.duration",
            unit="s",
            description="Duration of HTTP requests, excluding /metrics and /health.",
            explicit_bucket_boundaries_advisory=LATENCY_BUCKETS,
        )
        self.active_requests = meter.create_up_down_counter(
            "http.server.active_requests",
            unit="{request}",
            description="HTTP requests being handled right now.",
        )
        self.feed_fetches = meter.create_counter(
            "orion.feed.fetches",
            unit="{fetch}",
            description="Attempts to download the USGS feed, by outcome.",
        )
        self.feed_fetch_duration = meter.create_histogram(
            "orion.feed.fetch.duration",
            unit="s",
            description="Time to download and parse the USGS feed, including failed attempts.",
            explicit_bucket_boundaries_advisory=LATENCY_BUCKETS,
        )
        self.feed_cache_lookups = meter.create_counter(
            "orion.feed.cache.lookups",
            unit="{lookup}",
            description="Feed cache lookups, by result.",
        )
        self.feed_last_success = meter.create_gauge(
            "orion.feed.last_success.time",
            unit="s",
            description="Unix time of the last successful feed download.",
        )
        # The client's IP is deliberately not an attribute: every address would create a new
        # series. The metric says how much is being rejected; logs and traces say who it is.
        self.ratelimit_decisions = meter.create_counter(
            "orion.ratelimit.decisions",
            unit="{request}",
            description="Rate limit decisions on /earthquakes/near-me, by decision.",
        )

        def observe_limited_clients(options: CallbackOptions) -> Iterable[Observation]:
            yield Observation(count_limited_clients())

        # The limiter already knows this number, so it is read at each scrape rather than kept
        # up to date here. A client also stops counting when its window ends, with no request
        # to tell us so, which a gauge we set ourselves would miss.
        meter.create_observable_gauge(
            "orion.ratelimit.limited_clients",
            callbacks=[observe_limited_clients],
            unit="{client}",
            description="Client IPs rejected in their current window, and still being rejected.",
        )

        # A series does not exist until first used, and rate() cannot see the jump from "missing"
        # to 1. Adding 0 creates the known ones now, so the very first failure is visible.
        for outcome in FEED_OUTCOMES:
            self.feed_fetches.add(0, {"outcome": outcome})
        for result in CACHE_RESULTS:
            self.feed_cache_lookups.add(0, {"result": result})
        for decision in RATE_LIMIT_DECISIONS:
            self.ratelimit_decisions.add(0, {"decision": decision})
