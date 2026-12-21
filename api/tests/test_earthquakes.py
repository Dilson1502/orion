import httpx
import pytest

from orion.earthquakes.feed import parse_feed
from orion.earthquakes.geo import measure_distance_km
from orion.main import app as real_app
from tests.support import run_api

NEAR_ME = "/earthquakes/near-me"


def titles(response: httpx.Response) -> list[str]:
    return [location["title"] for location in response.json()["locations"]]


def test_results_are_sorted_by_distance_from_the_requested_point() -> None:
    with run_api() as client:
        new_york = client.get(NEAR_ME, params={"lat": 40.7128, "lon": -74.0060})
        tokyo = client.get(NEAR_ME, params={"lat": 35.6762, "lon": 139.6503, "num_earthquakes": 2})

    assert new_york.status_code == 200
    assert titles(new_york) == ["New York", "Lisbon", "Tokyo"]
    assert new_york.json()["locations"][0]["distance_km"] == 0
    assert new_york.json()["earthquakes"]["New York"] == 0
    assert titles(tokyo) == ["Tokyo", "New York"]


def test_date_window_includes_the_whole_end_day() -> None:
    # The read_metric earthquakes happened on 2023-11-14 at 22:13:20 UTC.
    with run_api() as client:
        same_day = {"start_date": "2023-11-14", "end_date": "2023-11-14"}
        day_before = {"start_date": "2023-11-13", "end_date": "2023-11-13"}
        assert len(titles(client.get(NEAR_ME, params={"lat": 0, "lon": 0, **same_day}))) == 3
        assert titles(client.get(NEAR_ME, params={"lat": 0, "lon": 0, **day_before})) == []


@pytest.mark.parametrize(
    "query",
    [
        "lat=91&lon=0",
        "lat=0&lon=180.1",
        "lat=nan&lon=0",
        "lat=0",
        "lat=0&lon=0&num_earthquakes=0",
        "lat=0&lon=0&start_date=2024-01-01",
        "lat=0&lon=0&start_date=2024-01-02&end_date=2024-01-01",
        "lat=0&lon=0&start_date=01/01/2024&end_date=2024-01-02",
    ],
)
def test_invalid_input_is_rejected_without_calling_usgs(query: str) -> None:
    def must_not_be_called(request: httpx.Request) -> httpx.Response:
        raise AssertionError("USGS should not be called")

    with run_api(must_not_be_called) as client:
        assert client.get(f"{NEAR_ME}?{query}").status_code == 422


def test_incomplete_features_are_skipped() -> None:
    content = b"""{"features": [
        {"id": "ok", "properties": {"title": null}, "geometry": {"coordinates": [1, 2, 3]}},
        {"id": null, "properties": {}, "geometry": {"coordinates": [1, 2, 3]}},
        {"id": "a", "properties": null, "geometry": {"coordinates": [1, 2, 3]}},
        {"id": "b", "properties": {}, "geometry": null},
        {"id": "c", "properties": {}, "geometry": {"coordinates": [1]}},
        {"id": "d", "properties": {}, "geometry": {"coordinates": [null, null, null]}}
    ]}"""
    [quake] = parse_feed(content)
    assert (quake.title, quake.longitude, quake.latitude) == ("Unknown earthquake", 1, 2)


def test_distance_matches_known_distances() -> None:
    assert measure_distance_km(0, 0, 1, 0) == pytest.approx(111.19, abs=0.01)
    assert measure_distance_km(40.7128, -74.0060, 51.5074, -0.1278) == pytest.approx(5570, abs=10)


def test_health_does_not_depend_on_usgs() -> None:
    with run_api(lambda request: httpx.Response(500)) as client:
        assert client.get("/health").json() == {"status": "ok"}


def test_default_app_is_importable() -> None:
    assert real_app.title == "Orion Earthquake API"
