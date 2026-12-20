"""Enforce the rate limit on a route, and record every decision as a metric, span and log.

main.py attaches `enforce_rate_limit` to the routes it protects, so those routes need not know
that a limit exists.
"""

import math

from fastapi import HTTPException, Request, Response
from opentelemetry.trace import StatusCode

from orion.ratelimit.limiter import FixedWindowLimiter
from orion.telemetry.instruments import Telemetry
from orion.telemetry.logs import logger

RESPONSES = {429: {"description": "This client IP made too many requests; see Retry-After"}}


async def enforce_rate_limit(request: Request, response: Response) -> None:
    """Reject a client IP's requests beyond the limit, as a FastAPI dependency.

    One event, three signals: the metric counts decisions, the span shows where the rejection
    happened in the request, and the log names the client and the limit.

    Args:
        request: The incoming request. TelemetryMiddleware has set `state.client_address`.
        response: The response being built, which gets X-RateLimit-Remaining.

    Raises:
        HTTPException: 429 with Retry-After once the client is over its limit.
    """
    limiter: FixedWindowLimiter = request.app.state.limiter
    telemetry: Telemetry = request.app.state.telemetry
    client = request.state.client_address
    with telemetry.tracer.start_as_current_span("ratelimit.check") as span:
        decision = limiter.check(client)
        outcome = "allowed" if decision.allowed else "rejected"
        telemetry.ratelimit_decisions.add(1, {"decision": outcome})
        span.set_attributes(
            {
                "client.address": client,
                "orion.ratelimit.decision": outcome,
                "orion.ratelimit.remaining": decision.remaining,
            }
        )
        if decision.allowed:
            response.headers["X-RateLimit-Remaining"] = str(decision.remaining)
            return
        retry_after = math.ceil(decision.retry_after)
        # Marking this step as failed makes it stand out in red in the trace. The request span
        # stays unmarked, because 4xx means the client did something wrong.
        span.add_event("rate_limited", {"orion.ratelimit.retry_after": retry_after})
        span.set_status(StatusCode.ERROR, "rate limited")
        logger.warning(
            "Rate limit exceeded by %s: more than %d requests in %.0f s, retry in %d s",
            client,
            limiter.limit,
            limiter.window,
            retry_after,
            extra={"decision": outcome, "client.address": client, "retry_after_s": retry_after},
        )
    raise HTTPException(
        429,
        "Too many requests from this address. Try again later.",
        headers={"Retry-After": str(retry_after), "X-RateLimit-Remaining": "0"},
    )
