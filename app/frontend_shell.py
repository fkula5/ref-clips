"""Serve the compiled Vue shell on browser routes and keep FastAPI as the same-origin API."""
import re
from pathlib import Path
from urllib.parse import parse_qs

from fastapi.responses import FileResponse


ROUTES = re.compile(
    r"(?:/|/auth/(?:login|reset)|/connection-error"
    r"|/matches(?:/new|/\d+(?:/edit|/describe)?)?"
    r"|/clips(?:/\d+)?|/recordings/\d+(?:/edit)?|/notifications(?:/settings)?"
    r"|/groups(?:/\d+(?:/review)?)?|/training-sets(?:/\d+(?:/clips/\d+)?)?"
    r"|/admin(?:/[a-z-]+)?|/sheets/\d+(?:/edit)?"
    r"|/self-assessments(?:/\d+(?:/edit)?)?|/referees/\d+"
    r"|/(?:s|set-password|unsubscribe)/[A-Za-z0-9_-]+"
    # Vue Router redirects the former Polish paths, preserving their query and fragment.
    r"|/mecze(?:/nowy|/\d+(?:/edycja|/opisywanie)?)?"
    r"|/klipy(?:/\d+)?|/nagrania/\d+(?:/edycja)?|/powiadomienia(?:/ustawienia)?"
    r"|/grupy(?:/\d+(?:/do-oceny)?)?|/zestawy(?:/\d+(?:/klipy/\d+)?)?"
    r"|/administracja(?:/[a-z-]+)?|/arkusze/\d+(?:/edycja)?"
    r"|/samooceny(?:/\d+(?:/edycja)?)?|/sedziowie/\d+)"
)
SHELL_HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer", "X-Robots-Tag": "noindex, nofollow"}


class VueShell:
    def __init__(self, app, *, directory: Path):
        self.app = app
        self.index = directory / "index.html"

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] not in ("GET", "HEAD"):
            await self.app(scope, receive, send)
            return
        path = scope["path"]
        headers = dict(scope["headers"])
        if b"hx-request" not in headers and (path.startswith("/auth/") or b"text/html" in headers.get(b"accept", b"")):
            query = parse_qs(scope["query_string"].decode("latin-1"), keep_blank_values=True)
            if query.get("view", [None])[0] != "classic" and ROUTES.fullmatch(path.rstrip("/") or "/"):
                response = FileResponse(self.index, media_type="text/html", headers=SHELL_HEADERS)
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)


class VaryAccept:
    """Routes answer HTML or JSON depending on `Accept`; shared caches must keep the two apart."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["path"].startswith(("/static/", "/assets/")):
            await self.app(scope, receive, send)
            return

        async def send_with_vary(message):
            if message["type"] == "http.response.start":
                headers = [(k, v) for k, v in message.get("headers", []) if k.lower() != b"vary"]
                current = [v.decode("latin-1") for k, v in message.get("headers", []) if k.lower() == b"vary"]
                values = [part.strip() for value in current for part in value.split(",") if part.strip()]
                if "*" not in values and not any(v.lower() == "accept" for v in values):
                    values.append("Accept")
                if values:
                    headers.append((b"vary", ", ".join(values).encode("latin-1")))
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_with_vary)
