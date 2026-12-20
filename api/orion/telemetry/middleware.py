"""Measure, log and trace every HTTP request, and identify the client that sent it."""

import ipaddress
import logging
import time
from uuid import uuid4

from opentelemetry.trace import SpanKind, StatusCode
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from orion.telemetry.instruments import Telemetry
from orion.telemetry.logs import logger, request_id

# Polled by machines every few seconds; counting them would bury the real traffic.
IGNORED_PATHS = frozenset({"/metrics", "/health"})
KNOWN_METHODS = frozenset({"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"})


class TelemetryMiddleware:
    """Measure, log and trace every HTTP request, including ones that crash.

    FastAPI can do this itself. It is written out here to show how it works, and main.py turns
    FastAPI's version off so that requests are not counted twice.
    """

    def __init__(self, app: ASGIApp, telemetry: Telemetry, trust_forwarded_for: bool) -> None:
        """Wrap an app.

        Args:
            app: The app whose requests are measured.
            telemetry: The instruments and tracer to record with.
            trust_forwarded_for: Take the client's IP from X-Forwarded-For; see config.py.
        """
        self.app = app
        self.telemetry = telemetry
        self.trust_forwarded_for = trust_forwarded_for

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Handle one request, recording its duration, status, log line and span."""
        if scope["type"] != "http" or scope["path"] in IGNORED_PATHS:
            await self.app(scope, receive, send)
            return

        # From here on, every log line written while handling this request carries its ID.
        current_id = uuid4().hex
        request_id.set(current_id)
        # Found once here, then read by the rate limiter as request.state.client_address.
        client = find_client_address(scope, self.trust_forwarded_for)
        scope.setdefault("state", {})["client_address"] = client

        # Clients can invent methods. Each new value would create new series, so group them.
        method = scope["method"] if scope["method"] in KNOWN_METHODS else "_OTHER"
        attributes = {"http.request.method": method, "url.scheme": scope["scheme"]}

        # If the app raises before responding, the client gets a 500, so that is the default.
        status = 500

        async def send_and_record_status(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                # A user can report this ID, and we can look up exactly what happened.
                MutableHeaders(scope=message)["X-Request-ID"] = current_id
            await send(message)

        # The query string is left out of logs and spans on purpose: it contains the user's
        # location. raw_path is still percent-encoded, so a path cannot smuggle in line breaks
        # and fake a log line.
        path = scope.get("raw_path", b"").decode("ascii", "replace")

        # The server span covers the whole request. Spans opened while handling it, here or in
        # the route, become its children. Unlike metric attributes, its attributes may be unique
        # values such as the real path and the client's IP.
        with self.telemetry.tracer.start_as_current_span(
            method,
            kind=SpanKind.SERVER,
            attributes={**attributes, "url.path": path, "client.address": client},
            # Recorded below, together with the 500 that the client actually receives.
            record_exception=False,
            set_status_on_exception=False,
        ) as span:
            # perf_counter never jumps, unlike the wall clock, which can be adjusted mid-request.
            start = time.perf_counter()
            self.telemetry.active_requests.add(1, attributes)
            try:
                await self.app(scope, receive, send_and_record_status)
            except Exception as error:
                span.record_exception(error)
                raise
            finally:
                # `finally` also runs on exceptions. Without it, crashes would go unmeasured and
                # active_requests would creep upwards forever.
                self.telemetry.active_requests.add(-1, attributes)
                finished = {**attributes, "http.response.status_code": status}
                # Use the route's template, never the raw path: a bot probing /a, /b, /c...
                # would create a series for each. Unknown paths get no route at all. The router
                # fills in scope["route"], so it can only be read after the app has run.
                route = getattr(scope.get("route"), "path", None)
                if route:
                    finished["http.route"] = route
                    span.update_name(f"{method} {route}")
                span.set_attributes(finished)
                # By convention a server span is an error only on 5xx. A 4xx such as 429 is the
                # client's mistake, and the server did its job by refusing it.
                if status >= 500:
                    span.set_status(StatusCode.ERROR)
                duration = time.perf_counter() - start
                self.telemetry.request_duration.record(duration, finished)
                # The same event as a log, with the same attributes. The log can also hold the
                # real path and the client's IP, which the metric cannot. It is written inside
                # the span, so it carries the span's trace ID.
                logger.log(
                    logging.ERROR if status >= 500 else logging.INFO,
                    "%s %s %d in %.0f ms",
                    method,
                    path,
                    status,
                    duration * 1000,
                    extra={**finished, "client.address": client},
                )


def find_client_address(scope: Scope, trust_forwarded_for: bool) -> str:
    """Find the IP address of the client that sent a request.

    Args:
        scope: The request's ASGI scope.
        trust_forwarded_for: Read X-Forwarded-For, which a proxy sets to the real client.
            Anyone can write that header, so trust it only behind a proxy you run.

    Returns:
        The address, or "unknown" if the server does not know it.
    """
    if trust_forwarded_for:
        for name, value in scope["headers"]:
            if name == b"x-forwarded-for":
                # "client, proxy1, proxy2": the first entry is the original client.
                first = value.decode("latin-1").split(",")[0].strip()
                try:
                    # Only a valid address gets through, so the header cannot inject text
                    # into logs and spans.
                    return str(ipaddress.ip_address(first))
                except ValueError:
                    break
    client = scope.get("client")
    return client[0] if client else "unknown"
