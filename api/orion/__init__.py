"""Find recent earthquakes near a point, and show how the API behaves while doing it.

Packages, one responsibility each:

  earthquakes   the domain: distances, the USGS feed and the /earthquakes routes
  ratelimit     limit how often each client IP may call the API
  telemetry     metrics, logs and traces, and the endpoints monitoring polls

`main.py` wires them together; `config.py` reads the settings.
"""
