import asyncio
from contextlib import asynccontextmanager
from urllib.parse import quote

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException

from app import audit, config, health, logfilter, permissions, watch
from app import video as vid
from app.csp import ContentSecurityPolicyMiddleware
from app.auth import PROTECTED, PUBLIC, SessionRefreshMiddleware, require
from app.privacy import SharePrivacyHeadersMiddleware
from app.db import get_db
from app.loaders import current_workspace
from app.initdb import init_db
from app.models import Job, User
from app.routers import (admin, auth, clips, clips_v2, describe, feedback, groups, matches, notifications, standalone,
                         referees, scoresheets, self_assessments, settings, share, share_links, sheets, training_sets, unsubscribe, uploads, videos,
                         watch as watch_routes, workspaces as workspace_routes)
from app.web import templates
from app.routers import frontend
from app.routers import invites as invite_routes
from app.frontend_shell import VaryAccept, VueShell


logfilter.install()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    sweeper = asyncio.create_task(watch.sweep_forever())
    yield
    sweeper.cancel()


# No public API docs: every page except login needs a session.
app = FastAPI(title="ref-clips", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(SessionRefreshMiddleware)
app.add_middleware(SharePrivacyHeadersMiddleware)
frontend_dist = config.FRONTEND_DIST
if not (frontend_dist / "index.html").is_file():
    raise RuntimeError(f"The built frontend is missing: {frontend_dist / 'index.html'} does not exist. Build it with "
                       "`cd frontend && npm ci --ignore-scripts && npm run build` and copy dist/ there, or point "
                       "REFCLIPS_FRONTEND_DIST at it (the Docker image already contains it).")
app.add_middleware(VueShell, directory=frontend_dist)
app.mount("/assets", StaticFiles(directory=frontend_dist / "assets"), name="vue-assets")


def _serve_icon(name: str, media_type: str) -> None:
    app.add_api_route(f"/{name}", lambda: FileResponse(frontend_dist / name, media_type=media_type),
                      methods=["GET", "HEAD"], include_in_schema=False)


for _name, _type in (("favicon.ico", "image/x-icon"), ("favicon.svg", "image/svg+xml"),
                     ("apple-touch-icon.png", "image/png")):
    _serve_icon(_name, _type)
app.add_middleware(VaryAccept)  # outside the Vue shell: it answers the same URLs as the JSON routes
app.add_middleware(ContentSecurityPolicyMiddleware)
app.add_middleware(audit.AuditMiddleware)  # last = outermost: sees the final status of every request

app.include_router(auth.public_router, dependencies=PUBLIC)
app.include_router(invite_routes.public_router, dependencies=PUBLIC)
app.include_router(invite_routes.router, dependencies=PROTECTED)
app.include_router(frontend.public_router)
app.include_router(frontend.router)
app.include_router(share.router)  # no session or CSRF: read-only public links
app.include_router(unsubscribe.router)  # no session or CSRF: the token in the URL is the proof
app.include_router(auth.router, dependencies=PROTECTED)
app.include_router(admin.router, dependencies=PROTECTED)
app.include_router(matches.router, dependencies=PROTECTED)
app.include_router(describe.router, dependencies=PROTECTED)
app.include_router(videos.router, dependencies=PROTECTED)
app.include_router(uploads.router, dependencies=PROTECTED)
app.include_router(standalone.router, dependencies=PROTECTED)  # before clips: /clips/new must not match /clips/{clip_id}
if config.ENABLE_V2_FEATURES:  # before clips: /clips/export.zip must not match /clips/{clip_id}
    app.include_router(clips_v2.router, dependencies=PROTECTED)
    app.include_router(videos.v2_router, dependencies=PROTECTED)
app.include_router(clips.router, dependencies=PROTECTED)
app.include_router(feedback.router, dependencies=PROTECTED)
app.include_router(share_links.router, dependencies=PROTECTED)
app.include_router(sheets.router, dependencies=PROTECTED)
app.include_router(self_assessments.router, dependencies=PROTECTED)
app.include_router(scoresheets.router, dependencies=PROTECTED)
app.include_router(notifications.router, dependencies=PROTECTED)
app.include_router(settings.router, dependencies=PROTECTED)
app.include_router(groups.router, dependencies=PROTECTED)
app.include_router(workspace_routes.router, dependencies=PROTECTED)
app.include_router(referees.router, dependencies=PROTECTED)
app.include_router(training_sets.router, dependencies=PROTECTED)
app.include_router(watch_routes.router, dependencies=PROTECTED)
app.include_router(watch_routes.ws_router)


def _is_file_navigation(request: Request) -> bool:
    """A browser opening a link (not an API call): errors are shown as a standalone page."""
    return "text/html" in request.headers.get("accept", "") and not request.url.path.startswith("/api/")


ERROR_HEADINGS = {403: "Brak dostępu", 404: "Nie znaleziono", 405: "Nieobsługiwana operacja",
                  413: "Plik za duży", 422: "Nieprawidłowe dane"}
ERROR_MESSAGES = {404: "Nie ma takiej strony lub została usunięta.",
                  405: "Ta operacja nie jest dostępna pod tym adresem.",
                  422: "Przesłane dane są niepoprawne. Wróć i sprawdź formularz."}


def error_page(request: Request, status_code: int, detail: str | None = None):
    generic = not detail or detail in ("Not Found", "Method Not Allowed")
    message = ERROR_MESSAGES.get(status_code, "Nie można wykonać operacji.") if generic else detail
    return templates.TemplateResponse(  # no menu and no session lookup
        request, "error_standalone.html", {"heading": ERROR_HEADINGS.get(status_code, "Nie można wykonać operacji"),
                                           "message": message},
        status_code=status_code, headers={"Cache-Control": "no-store"})


@app.exception_handler(RequestValidationError)
async def validation_error(request: Request, exc: RequestValidationError):
    if request.url.path.startswith("/s/"):  # public links: always the same plain page, no cookies
        return share.gone_response(request)
    if _is_file_navigation(request):
        return error_page(request, 422)
    return await request_validation_exception_handler(request, exc)


@app.exception_handler(HTTPException)
async def http_error(request: Request, exc: HTTPException):
    if request.url.path.startswith("/s/"):  # public links: every error (404, 405) looks the same
        return share.gone_response(request)
    if exc.status_code == 401:
        if (request.method == "GET" and not request.url.path.startswith("/api/")
                and request.headers.get("accept") != "application/json"):  # also plain <video>/<a> requests
            target = request.url.path + (f"?{request.url.query}" if request.url.query else "")
            return RedirectResponse(f"/auth/login?next={quote(target, safe='/')}", status_code=303)
        return JSONResponse({"detail": exc.detail}, status_code=401)
    if _is_file_navigation(request):
        return error_page(request, exc.status_code, str(exc.detail))
    return JSONResponse({"detail": exc.detail}, status_code=exc.status_code,
                        headers=getattr(exc, "headers", None))


@app.api_route("/health", methods=["GET", "HEAD"])
def health_check():
    """Public: no login or CSRF. Only names and states, never paths, numbers or exceptions."""
    checks = health.run_checks()
    ok = health.is_healthy(checks)
    body = {"status": "ok"} if ok else {"status": "error", "checks": checks}
    return JSONResponse(body, status_code=200 if ok else 503, headers={"Cache-Control": "no-store"})


@app.get("/api/status", dependencies=PROTECTED)
def status(db: Session = Depends(get_db), user: User = require(permissions.can_view),
           workspace_id: int | None = Depends(current_workspace)):
    counts = {}
    if workspace_id is not None:  # None: an account without a membership
        counts = dict(db.execute(select(Job.status, func.count()).group_by(Job.status)).all())
    return {"ffmpeg": vid.ffmpeg_available(), "jobs": counts}
