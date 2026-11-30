from __future__ import annotations

import hashlib
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import Request
from fastapi.responses import FileResponse
from fastapi.templating import Jinja2Templates
from jinja2 import pass_context
from markupsafe import Markup, escape

from app import (clip_list, config, feedback, flash, notify, pagination, retention, scoresheets, services, share,
                 training_sets, uploads)
from app.auth import set_anon_csrf_cookie
from app.db import SessionLocal
from app import models as m
from app import permissions
from app import video as vid
from app.security import new_token
from app.textutil import format_clock, normalize
from app.timeutil import ago, local as local_time

BASE = Path(__file__).parent
STATIC_DIR = BASE / "static"
templates = Jinja2Templates(directory=str(BASE / "templates"))
env = templates.env
env.filters["clock"] = format_clock
env.filters["local"] = local_time
env.filters["ago"] = ago


def human_bytes(value: int | float | None) -> str:
    if value is None:
        return "—"
    size = float(value)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            break
        size /= 1024
    if unit == "B":
        return f"{int(size)} B"
    return f"{size:.1f}".replace(".", ",") + f" {unit}"


def gb_label(value: int) -> str:
    """Polish GB label rounded down to 0.1 ("8,4 GB", "6 GB"), so a promised size never overstates the room."""
    tenths = int(value * 10 // config.GB)
    return (f"{tenths // 10}" if tenths % 10 == 0 else f"{tenths // 10},{tenths % 10}") + " GB"


def space_note(acceptable: int) -> str:
    if acceptable >= config.UPLOAD_MAX_BYTES:
        return ""
    if acceptable < config.GB:
        return "Na serwerze brakuje teraz miejsca na nowe nagranie — spróbuj później."
    return f"Na serwerze zmieści się teraz plik do {gb_label(acceptable)}."


def upload_space(user) -> dict:
    """The form's size check; `uploads.check_space` stays the authority when the upload is created."""
    with SessionLocal() as db:
        acceptable = min(uploads.acceptable_bytes(db, user), config.UPLOAD_MAX_BYTES)
        own = uploads.active_upload(db, user.id)
        active = {"filename": own.filename, "size": own.size_bytes} if own else None
    return {"max_bytes": config.UPLOAD_MAX_BYTES, "acceptable_bytes": acceptable,
            "acceptable_label": gb_label(acceptable), "note": space_note(acceptable), "active": active}


env.filters["filesize"] = human_bytes


def speed_label(bytes_per_second: float | None) -> str:
    return "—" if bytes_per_second is None else f"{human_bytes(bytes_per_second)}/s"


env.filters["speed"] = speed_label
env.filters["gb"] = gb_label


# Uniform colours are typed by hand: only the beginning of the name is recognised (e.g. "czerwone",
# "Czerwony").
COLOR_STEMS = {
    "bial": "#ffffff", "czerw": "#d32f2f", "nieb": "#1e6fd9", "granat": "#1a2a5a", "ziel": "#2e9d4a",
    "zolt": "#f2c500", "pomaran": "#f28c00", "czarn": "#111111", "ciemn": "#2b2f3a", "szar": "#9aa0aa",
    "fiolet": "#7b3fa0", "bordow": "#7b1f2e", "rozow": "#ec6fa0", "jasn": "#e6e9f0",
    "turkus": "#1fb5b0", "braz": "#6d4c2f",
}


def color_hex(name: str | None) -> str:
    key = normalize(name or "")
    return next((hex_ for stem, hex_ in COLOR_STEMS.items() if key.startswith(stem)), "")


@pass_context
def csrf_input(context) -> Markup:
    return Markup('<input type="hidden" name="csrf_token" value="{}">').format(
        escape(context.get("csrf_token", "")))


@lru_cache(maxsize=None)
def asset(path: str) -> str:
    """Static URL with a content hash, so a release never runs with a browser's cached old CSS/JS."""
    digest = hashlib.sha256((STATIC_DIR / path).read_bytes()).hexdigest()[:12]
    return f"/static/{path}?v={digest}"


def unread_count(user) -> int:
    """The top bar is on every page, so it counts with its own short session instead of every route."""
    with SessionLocal() as db:
        return notify.unread_count(db, user.id)


env.globals.update(
    page_query=pagination.page_query,
    unread_count=unread_count, bell_label=notify.bell_label, NOTIFICATION_KINDS=m.NOTIFICATION_KINDS,
    ffmpeg_ok=vid.ffmpeg_available,
    app_version=config.VERSION,
    asset=asset,
    ffmpeg_message=config.FFMPEG_MISSING_MESSAGE,
    csrf_input=csrf_input,
    invite_days=config.INVITE_DAYS, reset_minutes=config.PASSWORD_RESET_MINUTES,
    reset_cooldown=config.RESET_EMAIL_COOLDOWN_MINUTES,
    perm=permissions,
    USER_ROLES=m.USER_ROLES, OFFICIAL_FUNCTIONS=m.OFFICIAL_FUNCTIONS,
    SHEET_DIFFICULTIES=m.SHEET_DIFFICULTIES, SHEET_RESULT_MAX=config.SHEET_RESULT_MAX_CHARS,
    RATING_VERDICTS=m.RATING_VERDICTS, RATING_CHOICES=clip_list.RATING_CHOICES,
    SOURCE_CHOICES=clip_list.SOURCE_CHOICES,
    TEXT_MAX_CHARS=config.TEXT_MAX_CHARS, rating_edited=feedback.is_edited,
    VIDEO_STATUSES=m.VIDEO_STATUSES, CLIP_STATUSES=m.CLIP_STATUSES, PERIODS=m.PERIODS,
    period_for=lambda c: services.period_for(c.video.marks, c.time_sec),
    period_label=lambda c: services.period_label(c.video.marks, c.time_sec),
    period_short=lambda c: services.period_short(c.video.marks, c.time_sec),
    color_hex=color_hex,
    category_groups=services.category_groups,
    is_proposal=services.is_proposal,
    describe_block=services.describe_block,
    content_label=services.content_label,
    missing_periods_of=lambda v: (services.missing_periods(v.content, (mk.period for mk in v.marks))
                                  if v.status == "ready" and v.purged_at is None else []),
    NOTES_MAX_CHARS=config.NOTES_MAX_CHARS, NOTES_MAX_LINES=config.NOTES_MAX_LINES,
    max_upload_bytes=lambda: config.UPLOAD_MAX_BYTES,
    upload_space=upload_space,
    upload_chunk_bytes=config.UPLOAD_CHUNK_BYTES,
    expiry_note=retention.expiry_note, video_expiry_note=retention.video_expiry_note,
    clip_bounds=services.clip_range,
    DEFAULT_MARGIN=config.DEFAULT_MARGIN_BEFORE,
    SHARE_DAYS=config.SHARE_DAYS, SHARE_DEFAULT_DAYS=config.SHARE_DEFAULT_DAYS,
    SHARE_MAX_CLIPS=config.SHARE_MAX_CLIPS, public_title=share.public_title,
    public_filename=lambda c: services.clip_filename(c, with_referee=False),
    SCORESHEET_KINDS=scoresheets.KINDS, SCORESHEET_ACCEPT=scoresheets.ACCEPT,
    scoresheet_max_bytes=lambda: config.SCORESHEET_MAX_BYTES,
    scoresheet_max_files=lambda: config.SCORESHEET_MAX_FILES,
    set_official=training_sets.official_text, set_filename=training_sets.filename,
)


def render(request: Request, name: str, status_code: int = 200, **context):
    """A logged-in user gets their session's token; a logged-out one (login pages) gets the cookie token
    set on the first display of the form.
    """
    user = getattr(request.state, "user", None)
    anon_cookie = None
    if user is not None:
        csrf_token = request.state.session.csrf_token
    else:
        csrf_token = request.cookies.get(config.CSRF_COOKIE) or new_token()
        if csrf_token != request.cookies.get(config.CSRF_COOKIE):
            anon_cookie = csrf_token
    # A notice left by the previous request (POST -> 303 -> GET). Fragment requests (HTMX) leave it for the page.
    page_notice = None if is_htmx(request) else flash.read_page_notice(request)
    response = templates.TemplateResponse(
        request, name, {"user": user, "csrf_token": csrf_token, "page_notice": page_notice, **context},
        status_code=status_code)
    if page_notice:
        flash.clear_page_notice(request, response)
    if anon_cookie:
        set_anon_csrf_cookie(response, anon_cookie)
    return response


def is_htmx(request: Request) -> bool:
    """Restoring a page from history (back, with no HTMX cache copy) also carries HX-Request but swaps
    the whole body, so it is treated as plain navigation.
    """
    return "hx-request" in request.headers and "hx-history-restore-request" not in request.headers


def is_prefetch(request: Request) -> bool:
    return any(v.lower().startswith("prefetch") for v in (
        request.headers.get("purpose", ""), request.headers.get("sec-purpose", ""),
        request.headers.get("x-moz", "")))


def mark_seen(request: Request, db, **target) -> None:
    """Looking at a page counts as reading the notifications about it. Fragment refreshes and prefetches
    are not looking.
    """
    if is_htmx(request) or is_prefetch(request):
        return
    if notify.mark_target_read(db, request.state.user.id, **target):
        db.commit()


def comment_context(request: Request, db, **scope: int) -> dict:
    """Comments for a full page; HTMX refreshes of the page do not render them."""
    if is_htmx(request):
        return {"comments": None, "older_before": None}
    comments, older_before = feedback.comments_of(db, everything=request.query_params.get("comments") == "all",
                                                  **scope)
    return {"comments": comments, "older_before": older_before}


def back_url(request: Request) -> str | None:
    """Same site only (otherwise None)."""
    referer = urlsplit(request.headers.get("referer", ""))
    if not referer.netloc or referer.netloc != request.url.netloc or not referer.path.startswith("/"):
        return None
    target = referer.path + (f"?{referer.query}" if referer.query else "")
    current = request.url.path + (f"?{request.url.query}" if request.url.query else "")
    return None if target == current else target


def clip_json(c: m.Clip) -> dict:
    start, end = services.clip_range(c)
    position = services.period_position(c.video.marks, c.time_sec)
    return {
        "id": c.id,
        "video_id": c.video_id,
        "time_sec": c.time_sec,
        "clock": format_clock(c.time_sec),
        "period": position[0] if position else None,
        "period_clock": format_clock(position[1]) if position else None,
        "official": c.official_label or None,
        "category": c.category_label or None,
        "described": c.is_described,
        "description": c.description,
        "status": c.status,
        "error": c.error,
        "clip_start": start,
        "clip_end": end,
    }


def mark_json(mark: m.PeriodMark) -> dict:
    return {"id": mark.id, "period": mark.period, "time_sec": mark.time_sec,
            "clock": format_clock(mark.time_sec)}


def file_response(path: Path, media_type: str = "video/mp4", download_name: str | None = None):
    kwargs = {}
    if download_name:
        kwargs = {"filename": download_name, "content_disposition_type": "attachment"}
    return FileResponse(path, media_type=media_type, **kwargs)
