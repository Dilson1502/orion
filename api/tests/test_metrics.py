from collections.abc import Callable

import httpx
import pytest

from tests.support import read_metric, run_api, serve_feed

NEAR_ME = "/earthquakes/near-me"
QUERY = {"lat": 0, "lon": 0}
REQUESTS = "http_server_request_duration_seconds_count"


def test_requests_are_measured_by_route_and_status() -> None:
    with run_api() as client:
        client.get(NEAR_ME, params=QUERY)
        client.get(NEAR_ME, params={"lat": 91, "lon": 0})

        labels = {"http_route": NEAR_ME, "http_request_method": "GET"}
        assert read_metric(client, REQUESTS, **labels, http_response_status_code="200") == 1
        assert read_metric(client, REQUESTS, **labels, http_response_status_code="422") == 1
        assert read_metric(client, REQUESTS) == 2, "a request was counted twice"


def test_crashes_count_as_500_and_are_no_longer_active() -> None:
    with run_api() as client:
        assert client.get("/boom/one").status_code == 500
        assert client.get("/boom/two").status_code == 500

        # Two URLs, one series: the label is the route template.
        labels = {"http_route": "/boom/{item}", "http_response_status_code": "500"}
        assert read_metric(client, REQUESTS, **labels) == 2
        assert read_metric(client, "http_server_active_requests") == 0


def test_unknown_paths_and_methods_do_not_create_labels() -> None:
    with run_api() as client:
        client.get("/wp-admin")
        client.get("/.git/config")
        client.request("HACK", "/nope")
        exposed = client.get("/metrics").text

        assert read_metric(client, REQUESTS, http_response_status_code="404") == 3
        assert read_metric(client, REQUESTS, http_request_method="_OTHER") == 1
    assert "wp-admin" not in exposed
    assert "HACK" not in exposed


def test_metrics_and_health_are_not_counted() -> None:
    with run_api() as client:
        client.get("/health")
        client.get("/metrics")
        response = client.get("/metrics")
        assert read_metric(client, REQUESTS) == 0

    assert response.headers["content-type"].startswith("text/plain")
    assert 'service_name="orion-api"' in response.text
    assert 'orion_feed_fetches_total{outcome="timeout"} 0.0' in response.text


def test_cache_hits_and_misses() -> None:
    with run_api() as client:
        for _ in range(3):
            client.get(NEAR_ME, params=QUERY)

        assert read_metric(client, "orion_feed_cache_lookups_total", result="hit") == 2
        assert read_metric(client, "orion_feed_cache_lookups_total", result="miss") == 1
        assert read_metric(client, "orion_feed_fetches_total", outcome="success") == 1
        assert read_metric(client, "orion_feed_last_success_time_seconds") > 0


def test_expired_cache_is_fetched_again() -> None:
    with run_api(ttl=0) as client:
        client.get(NEAR_ME, params=QUERY)
        client.get(NEAR_ME, params=QUERY)
        assert read_metric(client, "orion_feed_fetches_total", outcome="success") == 2


Handler = Callable[[httpx.Request], httpx.Response]


def raises(error: type[httpx.RequestError]) -> Handler:
    def handler(request: httpx.Request) -> httpx.Response:
        raise error("simulated", request=request)

    return handler


@pytest.mark.parametrize(
    ("handler", "outcome"),
    [
        (raises(httpx.ReadTimeout), "timeout"),
        (raises(httpx.ConnectError), "network_error"),
        (lambda request: httpx.Response(503), "http_error"),
        (lambda request: httpx.Response(200, text="<html>"), "invalid_data"),
        (lambda request: httpx.Response(200, json=[]), "invalid_data"),
    ],
)
def test_feed_failures_return_502_with_their_outcome_and_are_not_cached(
    handler: Handler, outcome: str
) -> None:
    responses = [handler, serve_feed]
    with run_api(lambda request: responses.pop(0)(request)) as client:
        assert client.get(NEAR_ME, params=QUERY).status_code == 502
        assert client.get(NEAR_ME, params=QUERY).status_code == 200

        assert read_metric(client, "orion_feed_fetches_total", outcome=outcome) == 1
        assert read_metric(client, "orion_feed_fetches_total", outcome="success") == 1
        assert read_metric(client, "orion_feed_fetch_duration_seconds_count") == 2
