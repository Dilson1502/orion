"""Rate-limit lab: one client floods the API while two others use it normally.

  python lab/rate-limit/run.py            the incident: normal use, a flood, normal use again
  python lab/rate-limit/run.py --recover  also wait for the flood's window to end, and retry

The API allows each client IP 3 requests to /earthquakes/near-me per window (5 minutes unless
RATE_LIMIT_WINDOW_SECONDS says otherwise). The stack trusts X-Forwarded-For, which is how this
one script can play three different clients. Standard library only. See README.md for what to
look for in Grafana.
"""

import argparse
import random
import time
import urllib.error
import urllib.request
from datetime import datetime
from email.message import Message

# Not "localhost": Windows tries IPv6 first, which adds two seconds to every request.
API = "http://127.0.0.1:8000"
# Addresses reserved for documentation, so they cannot belong to anyone real. The normal clients
# get new addresses on every run: run twice within the window with fixed ones, and their earlier
# requests would push them over the limit too. The abuser keeps its address, so it is easy to find.
ALICE, BOB = (f"198.51.100.{n}" for n in random.sample(range(1, 255), 2))
ABUSER = "203.0.113.99"
# Locations only matter to the API; they are never logged.
PATH = "/earthquakes/near-me?lat=40.71&lon=-74.01&num_earthquakes=3"


def send_request(client: str, role: str) -> tuple[int, Message]:
    """Send one request as `client` and print a line of the timeline. Return the response."""
    request = urllib.request.Request(API + PATH, headers={"X-Forwarded-For": client})
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            status, headers = response.status, response.headers
    except urllib.error.HTTPError as error:
        status, headers = error.code, error.headers
    retry = headers.get("Retry-After")
    print(
        f"{datetime.now():%H:%M:%S}  {role:<7} {client:<15} {status}"
        f"  remaining={headers.get('X-RateLimit-Remaining', '-'):<2}"
        f"  {'retry in ' + retry + 's' if retry else '':<14}"
        f"  request_id={headers.get('X-Request-ID')}"
    )
    return status, headers


def print_section(text: str) -> None:
    """Print a heading in the timeline."""
    print(f"\n--- {text}")


def main() -> None:
    """Play the incident: normal use, a flood from one client, then normal use again."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--flood", type=int, default=15, help="requests in the flood (15)")
    parser.add_argument(
        "--recover", action="store_true", help="wait for the abuser's window to end, then retry"
    )
    arguments = parser.parse_args()
    started = datetime.now()

    print_section("1. Normal use: two clients, well under the limit")
    send_request(ALICE, "normal")
    time.sleep(2)
    send_request(BOB, "normal")
    time.sleep(5)

    print_section(f"2. The incident: {ABUSER} sends {arguments.flood} requests in a few seconds")
    for number in range(arguments.flood):
        send_request(ABUSER, "abuser")
        if number == arguments.flood // 2:
            # In the middle of the flood, a normal client is still served.
            send_request(ALICE, "normal")
        time.sleep(0.3)

    print_section("3. After the flood: normal clients are unaffected, the abuser is still blocked")
    time.sleep(5)
    send_request(BOB, "normal")
    status, headers = send_request(ABUSER, "abuser")

    if arguments.recover and status == 429:
        wait = int(headers["Retry-After"]) + 1
        print_section(f"4. Recovery: waiting {wait}s for the abuser's window to end")
        time.sleep(wait)
        send_request(ABUSER, "abuser")

    print(
        f"\nIncident window: {started:%H:%M:%S} to {datetime.now():%H:%M:%S}."
        f"\nOpen http://localhost:3000/d/orion-api?var-client_ip={ABUSER}"
        " and follow lab/rate-limit/README.md."
    )


if __name__ == "__main__":
    try:
        main()
    except (urllib.error.URLError, ConnectionError) as error:
        raise SystemExit(
            f"API not reachable: {error}. Start it: docker compose up -d --wait"
        ) from error
