"""Serve /earthquakes/near-me: the recent earthquakes closest to a point."""

from datetime import UTC, date, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel

from orion.earthquakes.feed import FeedError
from orion.earthquakes.geo import filter_by_window, find_nearest

router = APIRouter(prefix="/earthquakes", tags=["earthquakes"])


class NearbyEarthquake(BaseModel):
    title: str
    latitude: float
    longitude: float
    distance_km: int
    time: int | None


class EarthquakesResponse(BaseModel):
    """List the nearby earthquakes twice: as a title-to-distance map, and in full, nearest first."""

    earthquakes: dict[str, float]
    locations: list[NearbyEarthquake]


def convert_dates_to_window_ms(start: date | None, end: date | None) -> tuple[int, int] | None:
    """Convert inclusive UTC dates to a [start, end) range in milliseconds.

    Args:
        start: The first day included, or None.
        end: The last day included, or None.

    Returns:
        The range, or None when neither date is given.

    Raises:
        HTTPException: 422 if only one date is given, or start is after end.
    """
    if start is None and end is None:
        return None
    if start is None or end is None:
        raise HTTPException(422, "Both start_date and end_date are required.")
    if start > end:
        raise HTTPException(422, "start_date must be on or before end_date.")

    def to_midnight_ms(day: date) -> int:
        return int(datetime(day.year, day.month, day.day, tzinfo=UTC).timestamp() * 1000)

    return to_midnight_ms(start), to_midnight_ms(end) + int(
        timedelta(days=1).total_seconds() * 1000
    )


@router.get(
    "/near-me",
    responses={502: {"description": "Could not retrieve valid data from USGS"}},
)
async def find_earthquakes_near_me(
    request: Request,
    lat: Annotated[float, Query(ge=-90, le=90, examples=[40.7128])],
    lon: Annotated[float, Query(ge=-180, le=180, examples=[-74.006])],
    num_earthquakes: Annotated[int, Query(ge=1)] = 10,
    start_date: Annotated[date | None, Query(description="Inclusive UTC date")] = None,
    end_date: Annotated[date | None, Query(description="Inclusive UTC date")] = None,
) -> EarthquakesResponse:
    """Return the recent earthquakes closest to a point, nearest first."""
    window = convert_dates_to_window_ms(start_date, end_date)
    try:
        earthquakes = await request.app.state.feed.get()
    except FeedError as error:
        raise HTTPException(502, str(error)) from error

    if window is not None:
        earthquakes = filter_by_window(earthquakes, *window)
    locations = [
        NearbyEarthquake(
            title=quake.title,
            latitude=quake.latitude,
            longitude=quake.longitude,
            distance_km=distance,
            time=quake.time,
        )
        for quake, distance in find_nearest(earthquakes, lat, lon, num_earthquakes)
    ]
    return EarthquakesResponse(
        earthquakes={item.title: item.distance_km for item in locations},
        locations=locations,
    )
