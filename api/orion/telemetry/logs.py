"""Send the app's logs to Loki through OpenTelemetry, and give every request an ID.

How a log line travels:

  logger.warning(...)            ordinary Python logging, which still prints to the console too
  OpenTelemetryHandler           converts the line and adds the current request's ID
  BatchLogRecordProcessor        collects lines and sends them about once a second, in the
                                 background, so requests never wait for Loki
  OTLPLogExporter                posts them to Loki, where Grafana can search them

Unlike metrics, logs are pushed by us rather than collected by the server. And unlike metric
attributes, log attributes may be unique: Loki stores them next to the line without creating a
series for each value. That is why the request ID belongs here and never in a metric.

Each line also carries the trace and span IDs of the span open when it was written (see
tracing.py). Loki stores them as `trace_id` and `span_id`, and Grafana links them to Tempo.
"""

import logging
from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar

from opentelemetry import context
from opentelemetry.logs import LogRecord, SeverityNumber
from opentelemetry.sdk.logs import LoggerProvider
from opentelemetry.sdk.logs.export import BatchLogRecordProcessor, LogRecordExporter
from opentelemetry.sdk.resources import Resource

# Uvicorn already prints this logger to the console, and reports crashes on it.
logger = logging.getLogger("uvicorn.error")

# A ContextVar holds a separate value for each request, even when many run at the same time.
# Any code can log without being handed the ID: the handler finds it here.
request_id: ContextVar[str | None] = ContextVar("request_id", default=None)

SEVERITY = {
    logging.DEBUG: SeverityNumber.DEBUG,
    logging.INFO: SeverityNumber.INFO,
    logging.WARNING: SeverityNumber.WARN,
    logging.ERROR: SeverityNumber.ERROR,
    logging.CRITICAL: SeverityNumber.FATAL,
}

# What Python puts on every record. Anything else came from `extra={...}`.
STANDARD_FIELDS = frozenset(vars(logging.makeLogRecord({}))) | {"message", "asctime"}
# Uvicorn's duplicate of the message with terminal colour codes.
IGNORED_FIELDS = STANDARD_FIELDS | {"color_message"}


class OpenTelemetryHandler(logging.Handler):
    """Convert Python log records into OpenTelemetry ones."""

    def __init__(self, provider: LoggerProvider) -> None:
        super().__init__()
        self._otel_logger = provider.get_logger("orion.api")

    def emit(self, record: logging.LogRecord) -> None:
        """Convert one record, with its `extra` attributes and request ID, and pass it on."""
        attributes = {
            name: value for name, value in vars(record).items() if name not in IGNORED_FIELDS
        }
        if current := request_id.get():
            attributes["request_id"] = current
        self._otel_logger.emit(
            LogRecord(
                timestamp=int(record.created * 1_000_000_000),
                # The current context holds the open span, if any: the source of the trace ID.
                context=context.get_current(),
                severity_number=SEVERITY.get(record.levelno),
                severity_text=record.levelname,
                body=self.format(record),  # includes the traceback, if there is one
                attributes=attributes,
            )
        )


@contextmanager
def send_logs(exporter: LogRecordExporter | None) -> Generator[None]:
    """Send every line from `logger` to an exporter while the block runs.

    Args:
        exporter: Where to send logs, such as Loki. None keeps them on the console only.
    """
    if exporter is None:
        yield
        return
    # The same service name as in the metrics and traces. Shared names tie them together.
    provider = LoggerProvider(resource=Resource.create({"service.name": "orion-api"}))
    provider.add_log_record_processor(BatchLogRecordProcessor(exporter, schedule_delay_millis=1000))
    handler = OpenTelemetryHandler(provider)
    logger.addHandler(handler)
    try:
        yield
    finally:
        logger.removeHandler(handler)
        provider.shutdown()  # sends whatever is still waiting
