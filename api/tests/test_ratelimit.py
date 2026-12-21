import logging

import pytest
from opentelemetry.sdk.logs.export import InMemoryLogRecordExporter
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import SpanKind, StatusCode

from orion.ratelimit.limiter import FixedWindowLimiter
from orion.telemetry.middleware import find_client_address
from tests.support import read_metric, run_api

NEAR_ME = "/earthquakes/near-me"
QUERY = {"lat": 0, "lon": 0}
ABUSER = {"X-Forwarded-For": "203.0.113.66"}
DECISIONS = "orion_ratelimit_decisions_total"


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


# The limiter on its own


def test_the_fourth_request_in_a_window_is_rejected() -> None:
    limiter = FixedWindowLimiter(3, 300, clock=Clock())
    decisions = [limiter.check("a") for _ in range(4)]
    assert [d.allowed for d in decisions] == [True, True, True, False]
    assert [d.remaining for d in decisions] == [2, 1, 0, 0]


def test_each_client_has_its_own_window() -> None:
    limiter = FixedWindowLimiter(1, 300, clock=Clock())
    assert limiter.check("a").allowed
    assert not limiter.check("a").allowed
    assert limiter.check("b").allowed


def test_the_window_ends_and_the_count_starts_again() -> None:
    clock = Clock()
    limiter = FixedWindowLimiter(1, 300, clock=clock)
    limiter.check("a")
    clock.now += 100
    rejected = limiter.check("a")
    assert not rejected.allowed
    assert rejected.retry_after == pytest.approx(200)
    clock.now += 200
    assert limiter.check("a").allowed


def test_count_limited_clients_counts_only_current_rejections() -> None:
    clock = Clock()
    limiter = FixedWindowLimiter(1, 300, clock=clock)
    limiter.check("a")
    limiter.check("b")
    limiter.check("b")
    assert limiter.count_limited_clients() == 1
    clock.now += 300
    assert limiter.count_limited_clients() == 0


def test_expired_clients_are_forgotten() -> None:
    clock = Clock()
    limiter = FixedWindowLimiter(1, 300, clock=clock)
    for number in range(100):
        limiter.check(f"10.0.0.{number}")
    clock.now += 300
    limiter.check("10.0.1.1")
    assert len(limiter._windows) == 1


@pytest.mark.parametrize(
    ("header", "trusted", "expected"),
    [
        (b"203.0.113.9, 10.0.0.1", True, "203.0.113.9"),
        (b"2001:db8::1", True, "2001:db8::1"),
        (b"203.0.113.9", False, "172.17.0.1"),  # not behind a trusted proxy: ignore it
        (b"not-an-ip\nERROR fake", True, "172.17.0.1"),  # garbage never reaches logs
    ],
)
def test_find_client_address(header: bytes, trusted: bool, expected: str) -> None:
    scope = {"headers": [(b"x-forwarded-for", header)], "client": ("172.17.0.1", 5000)}
    assert find_client_address(scope, trusted) == expected


# The limiter inside the API


def test_rejection_is_counted_logged_and_traced(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="uvicorn.error")
    logs, spans = InMemoryLogRecordExporter(), InMemorySpanExporter()
    with run_api(rate_limit=3, log_exporter=logs, span_exporter=spans) as client:
        statuses = [client.get(NEAR_ME, params=QUERY, headers=ABUSER) for _ in range(4)]
        other = client.get(NEAR_ME, params=QUERY, headers={"X-Forwarded-For": "198.51.100.7"})

        # Metrics: how many, but never who.
        assert read_metric(client, DECISIONS, decision="allowed") == 4
        assert read_metric(client, DECISIONS, decision="rejected") == 1
        assert read_metric(client, "orion_ratelimit_limited_clients") == 1
        assert (
            read_metric(
                client,
                "http_server_request_duration_seconds_count",
                http_response_status_code="429",
            )
            == 1
        )
        assert "203.0.113.66" not in client.get("/metrics").text

    assert [r.status_code for r in statuses] == [200, 200, 200, 429]
    assert [r.headers["X-RateLimit-Remaining"] for r in statuses] == ["2", "1", "0", "0"]
    rejected = statuses[-1]
    assert 0 < int(rejected.headers["Retry-After"]) <= 300
    assert other.status_code == 200, "one client's abuse must not block another"

    # Logs: who, and why. The warning and the request line share the request ID and trace.
    records = [item.log_record for item in logs.get_finished_logs()]
    request_id = rejected.headers["X-Request-ID"]
    mine = [r for r in records if r.attributes.get("request_id") == request_id]
    warning, request = mine
    assert warning.severity_text == "WARNING"
    assert warning.attributes["decision"] == "rejected"
    assert warning.attributes["client.address"] == "203.0.113.66"
    assert "203.0.113.66" in warning.body and "more than 3 requests" in warning.body
    assert request.attributes["client.address"] == "203.0.113.66"
    assert request.body.startswith(f"GET {NEAR_ME} 429 in ")
    assert warning.trace_id == request.trace_id != 0

    # Traces: where it happened in the request.
    trace = [s for s in spans.get_finished_spans() if s.context.trace_id == warning.trace_id]
    by_name = {s.name: s for s in trace}
    assert set(by_name) == {f"GET {NEAR_ME}", "ratelimit.check"}, "rejected before the feed"
    server, check = by_name[f"GET {NEAR_ME}"], by_name["ratelimit.check"]
    assert server.kind == SpanKind.SERVER
    assert check.parent.span_id == server.context.span_id
    assert server.attributes["http.response.status_code"] == 429
    assert server.attributes["client.address"] == "203.0.113.66"
    assert server.status.status_code == StatusCode.UNSET, "4xx is not a server error"
    assert check.status.status_code == StatusCode.ERROR
    assert check.attributes["orion.ratelimit.decision"] == "rejected"
    assert [event.name for event in check.events] == ["rate_limited"]
