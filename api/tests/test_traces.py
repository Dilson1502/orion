import httpx
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import StatusCode

from tests.support import run_api

NEAR_ME = "/earthquakes/near-me"
QUERY = {"lat": 0, "lon": 0}


def test_an_allowed_request_traces_the_feed() -> None:
    spans = InMemorySpanExporter()
    with run_api(span_exporter=spans) as client:
        client.get(NEAR_ME, params=QUERY)
    names = {s.name: s for s in spans.get_finished_spans()}
    assert set(names) == {f"GET {NEAR_ME}", "ratelimit.check", "feed.get", "usgs.fetch"}
    assert names["feed.get"].attributes["orion.feed.cache.result"] == "miss"
    assert names["usgs.fetch"].parent.span_id == names["feed.get"].context.span_id
    assert names["usgs.fetch"].attributes["orion.feed.outcome"] == "success"
    assert "url.query" not in names[f"GET {NEAR_ME}"].attributes


def test_feed_failure_is_marked_on_its_span() -> None:
    spans = InMemorySpanExporter()
    with run_api(lambda request: httpx.Response(503), span_exporter=spans) as client:
        assert client.get(NEAR_ME, params=QUERY).status_code == 502
    names = {s.name: s for s in spans.get_finished_spans()}
    fetch = names["usgs.fetch"]
    assert fetch.status.status_code == StatusCode.ERROR
    assert fetch.attributes["orion.feed.outcome"] == "http_error"
    assert [event.name for event in fetch.events] == ["exception"]
    assert names[f"GET {NEAR_ME}"].status.status_code == StatusCode.ERROR


def test_crash_is_recorded_on_the_server_span() -> None:
    spans = InMemorySpanExporter()
    with run_api(span_exporter=spans) as client:
        client.get("/boom/x")
    (server,) = spans.get_finished_spans()
    assert server.name == "GET /boom/{item}"
    assert server.status.status_code == StatusCode.ERROR
    assert server.attributes["http.response.status_code"] == 500
