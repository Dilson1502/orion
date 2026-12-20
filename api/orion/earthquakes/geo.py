"""Measure and select earthquakes. Pure functions: no network, no metrics, easy to test."""

import heapq
import math
from collections.abc import Iterable
from dataclasses import dataclass

EARTH_RADIUS_KM = 6_371.0


@dataclass(frozen=True, slots=True)
class Earthquake:
    title: str
    latitude: float
    longitude: float
    time: int | None  # milliseconds since the Unix epoch, as USGS sends it


def measure_distance_km(lat_1: float, lon_1: float, lat_2: float, lon_2: float) -> float:
    """Measure the great-circle distance between two points with the haversine formula.

    Args:
        lat_1, lon_1: The first point, in degrees.
        lat_2, lon_2: The second point, in degrees.

    Returns:
        The distance in kilometres.
    """
    lat_1, lon_1, lat_2, lon_2 = map(math.radians, (lat_1, lon_1, lat_2, lon_2))
    a = (
        math.sin((lat_2 - lat_1) / 2) ** 2
        + math.cos(lat_1) * math.cos(lat_2) * math.sin((lon_2 - lon_1) / 2) ** 2
    )
    # Rounding can push `a` just outside 0..1 for opposite points on the globe.
    a = min(1.0, max(0.0, a))
    return EARTH_RADIUS_KM * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def filter_by_window(
    earthquakes: Iterable[Earthquake], start_ms: int, end_ms: int
) -> list[Earthquake]:
    """Keep the earthquakes with start <= time < end, dropping those without a time.

    Args:
        earthquakes: The earthquakes to filter.
        start_ms: The first millisecond included.
        end_ms: The first millisecond excluded.

    Returns:
        The earthquakes inside the window, in their original order.
    """
    return [quake for quake in earthquakes if quake.time and start_ms <= quake.time < end_ms]


def find_nearest(
    earthquakes: Iterable[Earthquake], latitude: float, longitude: float, count: int
) -> list[tuple[Earthquake, int]]:
    """Find the earthquakes closest to a point.

    Args:
        earthquakes: The earthquakes to search.
        latitude, longitude: The point, in degrees.
        count: The most earthquakes to return.

    Returns:
        Up to `count` (earthquake, distance in whole kilometres) pairs, closest first.
    """
    with_distance = (
        (
            quake,
            math.floor(measure_distance_km(latitude, longitude, quake.latitude, quake.longitude)),
        )
        for quake in earthquakes
    )
    return heapq.nsmallest(count, with_distance, key=lambda pair: pair[1])
