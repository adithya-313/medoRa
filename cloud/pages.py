"""Serves the owner app: plain files under /owner/, with strict rules for the browser.

App and API have the same address on purpose. The API never has to allow a request from another website, and a page elsewhere can do nothing with an owner's sign-in.

The files are built with `npm run build:owner` and lie in owner/ui. Without that folder the API works as before, only without the app.
"""

from __future__ import annotations

from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI
from starlette.middleware.gzip import GZipMiddleware
from starlette.staticfiles import StaticFiles
from starlette.types import ASGIApp, Message, Receive, Scope, Send

ADDRESS = "/owner"
BUILT = Path(__file__).parent.parent / "owner" / "ui"
# What the pages may do. The same text stands in owner/vite.config.ts, so that the browser tests run under it; a test compares both.
RULES = (
    "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; object-src 'none'; base-uri 'none'; "
    "frame-ancestors 'none'; form-action 'none'"
)
# Files with a fingerprint in their name never change. All others are asked for again each time.
FOREVER, ASK_AGAIN = "public, max-age=31536000, immutable", "no-cache"


class PageHeaders:
    """Adds the rules to every answer of the app's files."""

    def __init__(self, app: ASGIApp, rules: str) -> None:
        self.app = app
        self.rules = rules

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Pass the request on, and add headers when the answer begins."""

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                keep = FOREVER if "/assets/" in scope["path"] else ASK_AGAIN
                headers = {
                    "Content-Security-Policy": self.rules,
                    "X-Content-Type-Options": "nosniff",
                    # The address contains the code of the login page for a moment. It must not reach anybody else.
                    "Referrer-Policy": "no-referrer",
                    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
                    "Cache-Control": keep,
                }
                message["headers"] = [*message["headers"], *((name.lower().encode(), text.encode()) for name, text in headers.items())]  # fmt: skip
            await send(message)

        await self.app(scope, receive, send_with_headers)


def add_owner_pages(app: FastAPI, issuer: str, folder: Path = BUILT) -> bool:
    """Serve the app under /owner/.

    Args:
        app: The API.
        issuer: Address of the login page. The app fetches its tokens there, so the browser has to allow exactly this address.
        folder: The built files.

    Returns:
        False if the app was not built; then nothing is added.
    """
    if not (folder / "index.html").is_file():
        return False
    parts = urlsplit(issuer)
    rules = f"{RULES}; connect-src 'self' {parts.scheme}://{parts.netloc}"
    files = GZipMiddleware(StaticFiles(directory=folder, html=True), minimum_size=500)
    app.mount(ADDRESS, PageHeaders(files, rules), name="owner")
    return True
