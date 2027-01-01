from __future__ import annotations

from pathlib import Path

from fastapi import Request
from fastapi.responses import FileResponse
from fastapi.templating import Jinja2Templates

from app import config, notify, services, uploads, workspaces
from app.db import SessionLocal
from app import models as m
from app.textutil import format_clock, normalize

BASE = Path(__file__).parent
templates = Jinja2Templates(directory=str(BASE / "templates"))
env = templates.env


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
        own = uploads.active_upload(db, user)
        active = {"filename": own.filename, "size": own.size_bytes} if own else None
    return {"max_bytes": config.UPLOAD_MAX_BYTES, "acceptable_bytes": acceptable,
            "acceptable_label": gb_label(acceptable), "note": space_note(acceptable), "active": active}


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


def is_prefetch(request: Request) -> bool:
    return any(v.lower().startswith("prefetch") for v in (
        request.headers.get("purpose", ""), request.headers.get("sec-purpose", ""),
        request.headers.get("x-moz", "")))


def mark_seen(request: Request, db, **target) -> None:
    """Looking at a page counts as reading the notifications about it. Prefetches are not looking."""
    if is_prefetch(request):
        return
    context = workspaces.current(db, request.state.user, request.state.session)
    if notify.mark_target_read(db, request.state.user.id, context=context, **target):
        db.commit()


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
