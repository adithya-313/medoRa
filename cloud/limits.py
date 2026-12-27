"""Limits that every request passes before any other code sees it: how many, how big, how deeply nested.

They protect the API from floods and from requests that are built to exhaust it. The numbers are in
cloud/identity/settings.py (RequestLimits).
"""

from __future__ import annotations

import ipaddress
import json
import math
import re
import threading
import time
from collections.abc import Callable, Mapping

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from cloud.identity.settings import RequestLimits

WINDOW_SECONDS = 60.0
# A text in JSON: a quote, then anything except quotes (or characters after a backslash), then a quote.
JSON_TEXT = re.compile(rb'"(?:[^"\\]|\\.)*"', re.DOTALL)


# The only routes that take large requests: many bills at once (cloud/api/sync_routes.py) and files (cloud/api/import_routes.py).
LARGE_PATHS = ("/sync/events", "/imports")


class RateLimiter:
    """Counts requests per name within one minute.

    The counters live in this program's memory. If the API ever runs as several processes, each one counts for itself, so
    the real limit is the number here times the number of processes.
    """

    def __init__(self, per_minute: int, clock: Callable[[], float] = time.monotonic) -> None:
        """Start with empty counters.

        Args:
            per_minute: Requests allowed per name and minute.
            clock: Seconds that only ever count up; replaced in tests.
        """
        self.per_minute = per_minute
        self.clock = clock
        self.window_started = clock()
        self.counts: dict[str, int] = {}
        self.lock = threading.Lock()

    def seconds_to_wait(self, name: str) -> int:
        """Count one request. Returns 0 if it is allowed, otherwise the seconds until the next minute starts."""
        with self.lock:
            now = self.clock()
            if now - self.window_started >= WINDOW_SECONDS:
                # All counters are thrown away together, so the list cannot grow for longer than a minute.
                self.window_started = now
                self.counts = {}
            count = self.counts.get(name, 0) + 1
            self.counts[name] = count
            if count <= self.per_minute:
                return 0
            return max(1, math.ceil(self.window_started + WINDOW_SECONDS - now))


def address_group(address: str) -> str:
    """Return the name under which an internet address is counted.

    One IPv6 customer gets 2^64 addresses and could use a new one for each request. Their first half is the same, so that
    half is counted. IPv4 addresses are counted one by one.
    """
    try:
        parsed = ipaddress.ip_address(address)
    except ValueError:
        return address
    if parsed.version == 4:
        return address
    return str(ipaddress.ip_network(f"{parsed}/64", strict=False).network_address)


def json_depth(body: bytes) -> int:
    """Return how deeply brackets are nested in a JSON text, without parsing it.

    Example: {"a": [1, 2]} has depth 2. Brackets inside texts do not count, so texts are removed first. Counting is safe for
    any input, while a real parser can run out of memory on a hundred thousand opening brackets.
    """
    depth = deepest = 0
    for character in JSON_TEXT.sub(b"", body):
        if character in b"[{":
            depth += 1
            deepest = max(deepest, depth)
        elif character in b"]}":
            depth -= 1
    return deepest


async def send_refusal(
    send: Send, status: int, detail: str, headers: Mapping[str, str] | None = None
) -> None:
    """Answer with a short JSON error in the same form FastAPI uses."""
    body = json.dumps({"detail": detail}).encode("utf-8")
    all_headers = {"content-type": "application/json", "content-length": str(len(body)), **(headers or {})}
    raw_headers = [(name.encode("latin-1"), value.encode("latin-1")) for name, value in all_headers.items()]
    await send({"type": "http.response.start", "status": status, "headers": raw_headers})
    await send({"type": "http.response.body", "body": body})


class RequestLimitsMiddleware:
    """Checks every HTTP request against the limits before the application sees it."""

    def __init__(self, app: ASGIApp, limits: RequestLimits) -> None:
        """Wrap the application.

        Args:
            app: The application to protect.
            limits: The numbers.
        """
        self.app = app
        self.limits = limits
        self.addresses = RateLimiter(limits.requests_per_address)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Count the request, read its body up to the limit, check the nesting, and pass it on."""
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        # scope["client"] is (address, port). Behind a reverse proxy it must be configured to be the real customer's.
        client = scope.get("client") or ("unknown", 0)
        wait_seconds = self.addresses.seconds_to_wait(address_group(client[0]))
        if wait_seconds > 0:
            await send_refusal(send, 429, "too many requests", {"retry-after": str(wait_seconds)})
            return
        most = self.limits.large_bytes if scope["path"].endswith(LARGE_PATHS) else self.limits.body_bytes
        body = await self.read_body(receive, most)
        if body is None:
            await send_refusal(send, 413, f"the request is larger than {most} bytes")
            return
        if json_depth(body) > self.limits.json_depth:
            await send_refusal(
                send, 422, f"the request is nested deeper than {self.limits.json_depth} levels"
            )
            return
        await self.app(scope, replay_body(body, receive), send)

    async def read_body(self, receive: Receive, most: int) -> bytes | None:
        """Read the body piece by piece; None as soon as it is too large.

        The header Content-Length is not trusted, because the sender writes it. Only received bytes count.
        """
        parts: list[bytes] = []
        size = 0
        while True:
            message = await receive()
            if message["type"] != "http.request":
                return b"".join(parts)  # The sender hung up.
            part = message.get("body", b"")
            size += len(part)
            if size > most:
                return None
            parts.append(part)
            if not message.get("more_body", False):
                return b"".join(parts)


def replay_body(body: bytes, receive: Receive) -> Receive:
    """The body was already read, so hand it to the application once, as if it had just arrived."""
    was_sent = False

    async def receive_again() -> Message:
        """First call: the whole body. Later calls: whatever the server reports, such as a disconnect."""
        nonlocal was_sent
        if was_sent:
            return await receive()
        was_sent = True
        return {"type": "http.request", "body": body, "more_body": False}

    return receive_again
