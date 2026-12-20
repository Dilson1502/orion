"""Send the app's traces to Tempo through OpenTelemetry.

A trace is the story of one request. It is made of spans: each one is a step with a start, an end
and attributes, and each knows its parent. For /earthquakes/near-me it looks like:

  GET /earthquakes/near-me       the whole request                  telemetry/middleware.py
  ├── ratelimit.check            is this client over its limit?     ratelimit/guard.py
  └── feed.get                   the cached feed, or a wait for it  earthquakes/feed.py
      └── usgs.fetch             only on a cache miss               earthquakes/feed.py

Like attributes in logs, span attributes may be unique (a client's IP, a path), because spans
do not create time series. Every log line written inside a span carries its trace ID, so
Grafana can jump from a log line to its trace, and from a trace to its logs.

How a span travels:

  tracer.start_as_current_span()  our code opens a step; Python's context remembers it, so
                                  spans opened inside it become its children
  BatchSpanProcessor              collects finished spans and sends them in the background, so
                                  requests never wait for Tempo, and keep working without it
  OTLPSpanExporter                posts them to Tempo, where Grafana can search them
"""

from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SpanExporter


def create_tracer_provider(exporter: SpanExporter | None) -> TracerProvider:
    """Create the provider whose tracer opens every span.

    Args:
        exporter: Where to send finished spans, such as Tempo. Without one, spans still get
            IDs, which logs show, but are not sent anywhere.

    Returns:
        The provider. Shut it down on exit to send the spans still waiting.
    """
    # The same service name as in the metrics and logs. Shared names are what tie them together.
    provider = TracerProvider(resource=Resource.create({"service.name": "orion-api"}))
    if exporter is not None:
        provider.add_span_processor(BatchSpanProcessor(exporter, schedule_delay_millis=1000))
    return provider
