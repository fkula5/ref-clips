"""Serve the compiled Vue shell for browser navigations and keep FastAPI as the same-origin API.

A GET or HEAD that accepts `text/html` gets `index.html` unless the path belongs to the server (see `SERVER_OWNED`).
The Vue router decides what the address means, including its own "not found" page, so there is no list of pages
to keep in step with the router.
"""
import re
from pathlib import Path

from fastapi.responses import FileResponse, RedirectResponse


# Paths FastAPI answers even to a browser, which sends `Accept: text/html` when it opens a file link: the API,
# the built assets, uploads, the watch-room redirect, health, and every download, stream or PDF/ZIP export. Pages
# of the Vue app are never here. A new file or redirect route must match this pattern, otherwise a browser
# navigation to it gets the shell instead (tests/test_spa_fallback.py fails on such a route).
SERVER_OWNED = re.compile(
    r"/health|/(?:api|assets|uploads|watch)/.*|/s/[^/]+/.+"
    r"|.*/(?:download|file|stream|pdf|zip)|.*\.zip"
    r"|/(?:favicon\.(?:ico|svg)|apple-touch-icon\.png)"
)
# Addresses the server itself links to (notifications, redirects, e-mails) for pages that live under another
# path in the Vue app, and the former form pages (delete confirmations, edit and create forms, the notes editor)
# that the Vue app replaces with dialogs on the page they belong to. A target may carry a fragment. Checked
# before the fallback: the Vue router has no route for these paths.
ALIASES = (
    (re.compile(r"/matches/(\d+)/delete"), r"/matches/\1"),
    (re.compile(r"/groups/new"), "/groups"),
    (re.compile(r"/groups/(\d+)/(?:edit|delete)"), r"/groups/\1"),
    (re.compile(r"/sets/new"), "/training-sets"),
    (re.compile(r"/sets/(\d+)/(?:edit|delete)"), r"/training-sets/\1"),
    (re.compile(r"/sheets/(\d+)/delete"), r"/sheets/\1"),
    (re.compile(r"/videos/(\d+)/notes"), r"/recordings/\1"),
    (re.compile(r"/share-links/created"), "/clips"),
    (re.compile(r"/clips/(\d+)/comments/\d+/edit"), r"/clips/\1#komentarze"),
    (re.compile(r"/matches/(\d+)/comments/\d+/edit"), r"/matches/\1#komentarze"),
    (re.compile(r"/sets((?:/\d+(?:/clips/\d+)?)?)"), r"/training-sets\1"),
    (re.compile(r"/videos/(\d+)((?:/edit)?)"), r"/recordings/\1\2"),
    (re.compile(r"/settings/notifications"), "/notifications/settings"),
    (re.compile(r"/login"), "/auth/login"),
    (re.compile(r"/forgot-password"), "/auth/reset"),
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
        normalized = scope["path"].rstrip("/") or "/"
        # The login page answers any Accept: a session that expires while a <video> or download fetches a file
        # is redirected there by a request that does not ask for text/html.
        wants_page = b"text/html" in dict(scope["headers"]).get(b"accept", b"") or normalized.startswith("/auth/")
        if not wants_page or SERVER_OWNED.fullmatch(normalized):
            await self.app(scope, receive, send)
            return
        for pattern, replacement in ALIASES:
            if pattern.fullmatch(normalized):
                target, _, fragment = pattern.sub(replacement, normalized).partition("#")
                query_string = scope["query_string"].decode("latin-1")
                location = f"{target}?{query_string}" if query_string else target
                response = RedirectResponse(f"{location}#{fragment}" if fragment else location,
                                            status_code=302, headers={"Cache-Control": "no-store"})
                break
        else:
            response = FileResponse(self.index, media_type="text/html", headers=SHELL_HEADERS)
        await response(scope, receive, send)


class VaryAccept:
    """Routes answer HTML or JSON depending on `Accept`; shared caches must keep the two apart."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["path"].startswith("/assets/"):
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
