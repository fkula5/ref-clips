"""Serve the compiled Vue shell on browser routes and keep FastAPI as the same-origin API.

The shell answers only on the hosts in `REFCLIPS_VUE_HOSTS` (every host with `REFCLIPS_VUE_FRONTEND=1`) and
only for the pages the Vue app implements. Everything else (file downloads, the watch room's classic page,
...) stays with the server-rendered pages on the same host.
"""
import re
from pathlib import Path
from urllib.parse import parse_qs

from fastapi.responses import FileResponse, RedirectResponse


ROUTES = re.compile(
    r"(?:/|/auth/(?:login|reset)|/connection-error"
    r"|/matches(?:/new|/\d+(?:/edit|/describe)?)?"
    r"|/clips(?:/new|/\d+)?|/recordings/\d+(?:/edit)?|/notifications(?:/settings)?"
    r"|/groups(?:/\d+(?:/review)?)?|/training-sets(?:/\d+(?:/clips/\d+)?)?"
    r"|/admin(?:/(?:users|categories|sheet-elements|leagues|tags|retention|activity|audit))?|/sheets/\d+(?:/edit)?"
    r"|/self-assessments(?:/new|/\d+(?:/edit)?)?|/referees/\d+"
    r"|/(?:s|set-password|unsubscribe)/[A-Za-z0-9_-]+"
    # Vue Router redirects the former Polish paths, preserving their query and fragment.
    r"|/mecze(?:/nowy|/\d+(?:/edycja|/opisywanie)?)?"
    r"|/klipy(?:/nowy|/\d+)?|/nagrania/\d+(?:/edycja)?|/powiadomienia(?:/ustawienia)?"
    r"|/grupy(?:/\d+(?:/do-oceny)?)?|/zestawy(?:/\d+(?:/klipy/\d+)?)?"
    r"|/administracja(?:/(?:users|categories|sheet-elements|leagues|tags|retention|activity|audit))?|/arkusze/\d+(?:/edycja)?"
    r"|/samooceny(?:/nowa|/\d+(?:/edycja)?)?|/sedziowie/\d+)"
)
# Addresses the server itself links to (notifications, redirects, e-mails) for pages that live under another
# path in the Vue app, and the classic-only form pages (delete confirmations, edit and create forms, the notes
# editor) that the Vue app replaces with dialogs on the page they belong to. A target may carry a fragment.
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


def request_host(headers: dict[bytes, bytes]) -> str:
    """The Host header without port and trailing dot, lower case (IPv6 literals keep their brackets)."""
    host = headers.get(b"host", b"").decode("latin-1").strip().lower()
    host = host[:host.index("]") + 1] if host.startswith("[") else host.partition(":")[0]
    return host.rstrip(".")


class VueShell:
    def __init__(self, app, *, directory: Path, hosts: frozenset[str] | None = None):
        """`hosts` None means every host."""
        self.app = app
        self.index = directory / "index.html"
        self.hosts = hosts

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] not in ("GET", "HEAD"):
            await self.app(scope, receive, send)
            return
        path = scope["path"]
        headers = dict(scope["headers"])
        if (b"hx-request" not in headers and (path.startswith("/auth/") or b"text/html" in headers.get(b"accept", b""))
                and (self.hosts is None or request_host(headers) in self.hosts)):
            query_string = scope["query_string"].decode("latin-1")
            query = parse_qs(query_string, keep_blank_values=True)
            normalized = path.rstrip("/") or "/"
            classic = query.get("view", [None])[0] == "classic"
            if classic:
                if ROUTES.fullmatch(normalized) or any(pattern.fullmatch(normalized) for pattern, _ in ALIASES):
                    scope.setdefault("state", {})["classic_view"] = True  # read by the audit middleware
            else:
                if ROUTES.fullmatch(normalized):
                    response = FileResponse(self.index, media_type="text/html", headers=SHELL_HEADERS)
                    await response(scope, receive, send)
                    return
                for pattern, replacement in ALIASES:
                    if pattern.fullmatch(normalized):
                        target, _, fragment = pattern.sub(replacement, normalized).partition("#")
                        location = f"{target}?{query_string}" if query_string else target
                        response = RedirectResponse(f"{location}#{fragment}" if fragment else location,
                                                    status_code=302, headers={"Cache-Control": "no-store"})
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
