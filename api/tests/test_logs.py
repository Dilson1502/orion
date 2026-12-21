import logging

import httpx
import pytest
from opentelemetry.logs import LogRecord
from opentelemetry.sdk.logs.export import InMemoryLogRecordExporter

from tests.support import run_api

NEAR_ME = "/earthquakes/near-me"


@pytest.fixture
def exporter(caplog: pytest.LogCaptureFixture) -> InMemoryLogRecordExporter:
    caplog.set_level(logging.INFO, logger="uvicorn.error")
    return InMemoryLogRecordExporter()


def records(exporter: InMemoryLogRecordExporter) -> list[LogRecord]:
    return [item.log_record for item in exporter.get_finished_logs()]


def test_a_failed_request_and_its_cause_share_a_request_id(
    exporter: InMemoryLogRecordExporter,
) -> None:
    with run_api(lambda request: httpx.Response(503), log_exporter=exporter) as client:
        response = client.get(NEAR_ME, params={"lat": 12.34, "lon": 56.78})

    cause, request = records(exporter)
    assert cause.severity_text == "WARNING"
    assert cause.attributes["outcome"] == "http_error"
    assert "503" in cause.body
    assert request.severity_text == "ERROR"
    assert request.body.startswith(f"GET {NEAR_ME} 502 in ")
    assert request.attributes["http.route"] == NEAR_ME
    assert request.attributes["http.response.status_code"] == 502

    ids = {cause.attributes["request_id"], request.attributes["request_id"]}
    assert ids == {response.headers["X-Request-ID"]}


def test_each_request_gets_its_own_id(exporter: InMemoryLogRecordExporter) -> None:
    with run_api(log_exporter=exporter) as client:
        ids = {client.get("/nope").headers["X-Request-ID"] for _ in range(3)}
    assert len(ids) == 3
    assert {record.attributes["request_id"] for record in records(exporter)} == ids


def test_location_is_not_logged_and_paths_cannot_fake_lines(
    exporter: InMemoryLogRecordExporter,
) -> None:
    with run_api(log_exporter=exporter) as client:
        client.get(NEAR_ME, params={"lat": 12.34, "lon": 56.78})
        client.get("/x%0AERROR%20fake")
    bodies = [record.body for record in records(exporter)]
    assert not any("12.34" in body or "\n" in body for body in bodies)


def test_health_and_metrics_are_not_logged(exporter: InMemoryLogRecordExporter) -> None:
    with run_api(log_exporter=exporter) as client:
        client.get("/health")
        client.get("/metrics")
    assert records(exporter) == []
