"""End-to-end check of the running stack. Standard library only.

python verify.py                 send traffic and check everything
python verify.py --traffic 120   only send traffic, for 120 seconds
"""

import argparse
import itertools
import json
import math
import random
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from email.message import Message
from pathlib import Path
from typing import Any

# Not "localhost": Windows tries IPv6 first, which adds two seconds to every request.
API = "http://127.0.0.1:8000"
PROMETHEUS = "http://127.0.0.1:9090"
GRAFANA = "http://127.0.0.1:3000"
DASHBOARD = "orion-api"
DASHBOARD_FILE = (
    Path(__file__).resolve().parents[3] / "monitoring/grafana/dashboards/orion-api.json"
)
# Download time needs two downloads, and the feed is cached for 60 seconds.
DEADLINE_SECONDS = 150

TEMPO = "http://127.0.0.1:3200"

# Each client IP may make only 3 requests in 5 minutes, and the stack trusts X-Forwarded-For
# (see docker-compose.yml). Normal traffic plays a new client per request, so it is never
# limited; one abusive client keeps sending, so the rate-limit panels have data too.
ABUSER = "203.0.113.66"
_new_clients = (f"10.{n >> 16 & 255}.{n >> 8 & 255}.{n & 255}" for n in itertools.count(1))

TRAFFIC = [
    ("/earthquakes/near-me?lat=40.71&lon=-74.01", None, {200}),
    ("/earthquakes/near-me?lat=35.68&lon=139.65&num_earthquakes=50", None, {200}),
    ("/earthquakes/near-me?lat=4.71&lon=-74.07&num_earthquakes=5", None, {200}),
    ("/earthquakes/near-me?lat=999&lon=0", None, {422}),
    ("/does-not-exist", None, {404}),
    # Allowed 3 times at the start of each of its windows, refused the rest of the time.
    ("/earthquakes/near-me?lat=40.71&lon=-74.01", ABUSER, {200, 429}),
]


def fetch_json(url: str) -> dict[str, Any]:
    """GET a URL and return its JSON body, which is an object for every API used here."""
    with urllib.request.urlopen(url, timeout=15) as response:
        return json.load(response)


def send_request(path: str, client: str | None = None) -> tuple[int, Message]:
    """GET from the API as `client`, by default a new one; return the status and headers."""
    request = urllib.request.Request(
        API + path, headers={"X-Forwarded-For": client or next(_new_clients)}
    )
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            return response.status, response.headers
    except urllib.error.HTTPError as error:
        return error.code, error.headers


def send_traffic(seconds: float, abuser: bool = True) -> set[str]:
    """Send a steady mix of requests; return the unexpected responses.

    Without the abuser, as with --traffic, the rate-limit panels stay quiet for the lab.
    """
    unexpected = set()
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        for path, client, expected in TRAFFIC:
            if client == ABUSER and not abuser:
                continue
            status, _ = send_request(path, client)
            if status not in expected:
                unexpected.add(f"{path} returned {status}, expected {sorted(expected)}")
            time.sleep(0.1)
    return unexpected


def fill_in(expression: str, client_ip: str = ".*") -> str:
    """Replace the dashboard variables in a query, as Grafana's page does before running it.

    By default they are at the dashboard's defaults: every level, request and client.
    """
    variables = {
        "$__rate_interval": "20s",
        "$__range": "15m",
        "$client_ip": client_ip,
        "$compute_usd_per_second": "0.0000166667",
        "$api_usd_per_request": "0.01",
        "$request_id": "",
        "$level": ".*",
    }
    for name, value in variables.items():
        expression = expression.replace(name, value)
    return expression


def check_panel_has_data(datasource: str, expression: str, client_ip: str = ".*") -> bool:
    """Run one panel query against its datasource; return whether it found anything."""
    expression = fill_in(expression, client_ip)
    if datasource == "loki":
        return bool(find_logs(expression) or query_loki_metric(expression))
    if datasource == "tempo":
        return bool(find_traces(expression))
    return check_prometheus_has_data(expression)


def query_loki_metric(expression: str) -> list[dict[str, Any]]:
    """Run a LogQL metric query such as count_over_time; return its series."""
    query = urllib.parse.urlencode({"query": expression})
    url = f"{GRAFANA}/api/datasources/proxy/uid/loki/loki/api/v1/query?{query}"
    try:
        return fetch_json(url)["data"]["result"]
    except urllib.error.HTTPError as error:
        if error.code >= 500:
            return []
        raise SystemExit(
            f"FAIL  log query rejected ({error.code}): {expression}\n{error.read()}"
        ) from error


def find_traces(traceql: str) -> list[str]:
    """Search Tempo through Grafana; return the trace IDs found in the last 10 minutes."""
    now = int(time.time())
    parameters = urllib.parse.urlencode({"q": traceql, "start": now - 600, "end": now})
    url = f"{GRAFANA}/api/datasources/proxy/uid/tempo/api/search?{parameters}"
    try:
        return [trace["traceID"] for trace in fetch_json(url).get("traces", [])]
    except urllib.error.HTTPError as error:
        if error.code >= 500:
            return []  # Tempo needs some seconds after starting
        raise SystemExit(
            f"FAIL  trace query rejected ({error.code}): {traceql}\n{error.read()}"
        ) from error


def list_clients_in_logs(expression: str) -> set[str]:
    """Return the client_address of every line a log query returns."""
    query = expression + " | line_format `{{.client_address}}`"
    return set(find_logs(query))


def check_prometheus_has_data(expression: str) -> bool:
    """Run a Prometheus query through Grafana, as the dashboard does; return whether it has data."""
    query = urllib.parse.urlencode({"query": expression})
    url = f"{GRAFANA}/api/datasources/proxy/uid/prometheus/api/v1/query?{query}"
    try:
        result = fetch_json(url)["data"]["result"]
    except urllib.error.HTTPError as error:
        raise SystemExit(
            f"FAIL  query rejected ({error.code}): {expression}\n{error.read()}"
        ) from error
    return any(not math.isnan(float(series["value"][1])) for series in result)


def find_logs(query: str) -> list[str]:
    """Search Loki through Grafana; return the matching lines from the last 10 minutes."""
    parameters = urllib.parse.urlencode(
        {"query": query, "start": time.time_ns() - 600 * 10**9, "limit": 100}
    )
    url = f"{GRAFANA}/api/datasources/proxy/uid/loki/loki/api/v1/query_range?{parameters}"
    try:
        streams = fetch_json(url)["data"]["result"]
    except urllib.error.HTTPError as error:
        if error.code >= 500:
            return []  # Loki needs some seconds after starting
        raise SystemExit(
            f"FAIL  log query rejected ({error.code}): {query}\n{error.read()}"
        ) from error
    return [line for stream in streams if "stream" in stream for _, line in stream["values"]]


def find_logs_of_one_request() -> bool:
    """Make a request, then look its log up by the ID it returned."""
    _, headers = send_request(TRAFFIC[0][0])
    request_id = headers["X-Request-ID"]
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        lines = find_logs(f'{{service_name="orion-api"}} | request_id="{request_id}"')
        if any("GET /earthquakes/near-me 200" in line for line in lines):
            return True
        time.sleep(2)
    return False


def probe_rate_limit() -> tuple[bool, list[int], str]:
    """Send 4 requests as a new client; return whether only the 4th was refused."""
    client = f"198.18.{random.randrange(256)}.{random.randrange(1, 255)}"
    responses = [send_request(TRAFFIC[0][0], client) for _ in range(4)]
    statuses = [status for status, _ in responses]
    status, headers = responses[-1]
    good = statuses == [200, 200, 200, 429] and int(headers.get("Retry-After", 0)) > 0
    return good, statuses, headers["X-Request-ID"]


def trace_rejection(request_id: str) -> tuple[bool, str]:
    """Find the rejection's log by request ID, then the trace that log points to."""
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        query = (
            f'{{service_name="orion-api"}} | request_id="{request_id}" | decision="rejected"'
            " | line_format `{{.trace_id}}`"
        )
        trace_ids = [line for line in find_logs(query) if line]
        if trace_ids:
            try:
                with urllib.request.urlopen(f"{TEMPO}/api/traces/{trace_ids[0]}", timeout=15):
                    pass
            except urllib.error.HTTPError:
                time.sleep(2)
                continue  # Tempo has not received it yet
            # And back: the query behind a span's logs link in Grafana (datasources/tempo.yml).
            back = find_logs(f'{{service_name="orion-api"}} | trace_id="{trace_ids[0]}"')
            if not any("Rate limit exceeded" in line for line in back):
                return False, "the trace's logs link would find no lines"
            return True, ""
        time.sleep(2)
    return False, "rejection log or its trace not found"


def verify_stack() -> bool:
    failures = []

    def check(name: str, passed: object, detail: object = "") -> None:
        print(f"{'ok  ' if passed else 'FAIL'}  {name}{'' if passed else f': {detail}'}")
        if not passed:
            failures.append(name)

    check("API is healthy", fetch_json(f"{API}/health") == {"status": "ok"})
    unexpected = send_traffic(15)
    check("API answers as expected", not unexpected, "; ".join(sorted(unexpected)))

    limited, statuses, rejected_id = probe_rate_limit()
    check("The 4th request from one IP is refused with 429", limited, statuses)

    targets = fetch_json(f"{PROMETHEUS}/api/v1/targets")["data"]["activeTargets"]
    down = [f"{t['scrapeUrl']} {t['lastError']}" for t in targets if t["health"] != "up"]
    check("Prometheus reaches the API", targets and not down, down or "no targets")

    groups = fetch_json(f"{PROMETHEUS}/api/v1/rules")["data"]["groups"]
    rules = [rule for group in groups for rule in group["rules"]]
    broken = [
        f"{rule['name']} {rule.get('lastError')}" for rule in rules if rule["health"] == "err"
    ]
    check(f"Alert rules load ({len(rules)})", rules and not broken, broken or "no rules")

    dashboard = fetch_json(f"{GRAFANA}/api/dashboards/uid/{DASHBOARD}")["dashboard"]
    queries = [
        (panel["title"], target["datasource"]["uid"], target.get("expr") or target["query"])
        for panel in dashboard["panels"]
        for target in panel.get("targets", [])
    ]
    check(f"Grafana has the dashboard ({len(queries)} queries)", queries, "no queries")

    # Without this, every check below could pass against an old copy of the dashboard.
    on_disk = json.loads(DASHBOARD_FILE.read_text(encoding="utf-8"))["panels"]
    stale = dashboard["panels"] != on_disk
    check("Grafana shows the current file", not stale, "wait 15s, or restart grafana")

    check("A request's log can be found by its ID", find_logs_of_one_request(), "not in Loki")
    check("The rejection's log leads to its trace", *trace_rejection(rejected_id))

    print("...   waiting for every panel to have data (can take two minutes on a new stack)")
    deadline = time.monotonic() + DEADLINE_SECONDS
    pending = queries
    while pending and time.monotonic() < deadline:
        send_traffic(5)
        pending = [query for query in pending if not check_panel_has_data(*query[1:])]
    for title, _, expression in pending:
        check(f"Panel '{title}'", False, f"no data from {expression}")
    if not pending:
        check("Every panel query returns data", True)

    # The abusive client's requests are in every rate-limit panel, so filtering by its IP must
    # still find data. This catches queries that break once the Client IP box is filled in.
    filtered = [query for query in queries if "client_ip" in query[2]]
    empty = [title for title, *query in filtered if not check_panel_has_data(*query, ABUSER)]
    check(f"Panels filter by client IP ({len(filtered)})", filtered and not empty, empty)
    # Exactly that IP: 10.0.0.1 must not also bring back 10.0.0.10.
    others = {
        found
        for _, datasource, expression in filtered
        if datasource == "loki"
        for found in list_clients_in_logs(fill_in(expression, ABUSER))
    } - {ABUSER}
    check("The client IP filter is exact", not others, sorted(others)[:5])

    return not failures


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--traffic", type=int, metavar="SECONDS", help="only send traffic")
    arguments = parser.parse_args()
    try:
        if arguments.traffic:
            print(f"Sending traffic for {arguments.traffic}s. Watch {GRAFANA}")
            sys.exit(1 if send_traffic(arguments.traffic, abuser=False) else 0)
        sys.exit(0 if verify_stack() else 1)
    except (urllib.error.URLError, ConnectionError, TimeoutError) as error:
        sys.exit(f"FAIL  stack not reachable: {error}. Is it running? docker compose up -d --wait")
