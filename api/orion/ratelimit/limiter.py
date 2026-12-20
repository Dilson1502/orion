"""Count requests per client in a fixed window of time, and decide which to allow.

With a limit of 3 per 300 seconds, a client's first request opens a 5-minute window. Its 4th
request inside that window, and every one after, is rejected. When the window ends the client
starts again from zero. Rejected requests count too, so an abusive client cannot keep its window
open by retrying.

Plain Python with no telemetry, so it can be tested on its own. guard.py records the decisions.
"""

import time
from collections.abc import Callable
from dataclasses import dataclass


@dataclass(frozen=True)
class Decision:
    allowed: bool
    remaining: int  # requests still allowed in this window
    retry_after: float  # seconds until the window ends and the client starts again


class FixedWindowLimiter:
    """Count requests per client in memory.

    That works only because the API runs a single process. The counts are reset when it
    restarts. No `await` happens inside `check`, so concurrent requests cannot interleave in it.
    """

    def __init__(
        self, limit: int, window_seconds: float, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self.limit = limit
        self.window = window_seconds
        self._clock = clock
        # client -> (when its window started, requests made in it)
        self._windows: dict[str, tuple[float, int]] = {}
        self._last_cleanup = clock()

    def check(self, client: str) -> Decision:
        """Count one request from a client and decide whether to allow it.

        Args:
            client: Any stable identifier of the client, such as its IP address.

        Returns:
            The decision, with what is left of the client's window.
        """
        now = self._clock()
        self._forget_expired(now)
        started, count = self._windows.get(client, (now, 0))
        if now - started >= self.window:
            started, count = now, 0
        count += 1
        self._windows[client] = (started, count)
        return Decision(
            allowed=count <= self.limit,
            remaining=max(self.limit - count, 0),
            retry_after=started + self.window - now,
        )

    def count_limited_clients(self) -> int:
        """Count the clients rejected in their current window, and still being rejected.

        Returns:
            The number of such clients.
        """
        now = self._clock()
        return sum(
            1
            for started, count in self._windows.values()
            if now - started < self.window and count > self.limit
        )

    def _forget_expired(self, now: float) -> None:
        """Drop the clients whose window has ended, at most once per window."""
        # Without this, every address ever seen would stay in memory.
        if now - self._last_cleanup < self.window:
            return
        self._last_cleanup = now
        self._windows = {
            client: entry for client, entry in self._windows.items() if now - entry[0] < self.window
        }
