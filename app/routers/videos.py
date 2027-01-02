from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, FiniteFloat
from sqlalchemy import select
from sqlalchemy.orm import Session, object_session

from app import archive, config, permissions, services, sharing, watch
from app.auth import require, via_match
from app.db import get_db
from app.loaders import current_workspace, get_clip, get_mark, get_match, get_video
from app.models import PERIODS, Category, Clip, Match, PeriodMark, User, Video
from app.notes_parser import parse_notes, parse_time
from app.storage import storage
from app.textutil import format_clock
from app.web import clip_json, file_response, mark_json

router = APIRouter()
v2_router = APIRouter()  # arbitrary clip ranges: mounted only with REFCLIPS_V2_FEATURES (see app/main.py)

can_upload_video = via_match(permissions.can_upload_to_match)
can_download_recording = via_match(permissions.can_download_recording)
can_manage_video_clips = via_match(permissions.can_manage_clips)


@router.get("/videos/{video_id}/stream")
def stream_video(video: Video = Depends(get_video), user: User = require(permissions.can_view)):
    return file_response(_proxy_file(video))


@router.get("/videos/{video_id}/download")
def download_video(video: Video = Depends(get_video),
                   user: User = require(can_download_recording, get_video)):
    return file_response(_proxy_file(video), download_name=services.recording_filename(video))


def _proxy_file(video: Video) -> Path:
    if video.purged_at is not None:
        raise HTTPException(409, "Pełne nagranie zostało usunięte")
    if video.status != "ready" or not video.proxy_path or not storage.exists(video.proxy_path):
        raise HTTPException(409, "Wersja robocza nie jest jeszcze gotowa")
    return storage.local_path(video.proxy_path)


@router.post("/videos/{video_id}/retry")
def retry_video(db: Session = Depends(get_db), video: Video = Depends(get_video),
                user: User = require(can_upload_video, get_video)):
    """only while the original exists (it is deleted after a successful conversion)"""
    if video.status != "error":
        raise HTTPException(409, "Konwersję można ponowić tylko po błędzie")
    if not video.original_path or not storage.exists(video.original_path):
        raise HTTPException(409, "Oryginał został już usunięty — ponowna konwersja jest niemożliwa. "
                                 "Wgraj plik jeszcze raz.")
    services.queue_transcode(db, video)
    db.commit()
    return Response(status_code=204)


@router.get("/videos/{video_id}/edit")
def edit_video_form(video: Video = Depends(get_video), user: User = require(can_upload_video, get_video)):
    return JSONResponse({
        "id": video.id, "name": video.display_name, "label": video.label or "",
        "match_id": video.match_id, "purged": video.purged_at is not None,
        "kind": _content_kind(video.content), "checked": services.declared_periods(video.content) or [],
        "periods": PERIODS,
    }, headers={"Cache-Control": "no-store"})


@router.post("/videos/{video_id}/update")
def update_video(label: str = Form(""), content_kind: str = Form("full"),
                 periods: list[str] = Form([]), confirm_marks: str = Form(""),
                 db: Session = Depends(get_db), video: Video = Depends(get_video),
                 user: User = require(can_upload_video, get_video)):
    """After the full recording is removed only the label changes: the declaration and quarter markers
    are frozen (clip quarters must stay as they were).
    """
    if video.purged_at is not None:
        video.label = label.strip()[:100]
        db.commit()
        return JSONResponse({"match_id": video.match_id})
    try:
        content = services.content_from_form(content_kind, periods)
    except services.MatchFormError as exc:
        raise HTTPException(422, str(exc)) from exc
    change = services.plan_content_change(video, content)
    if change.needs_confirmation and confirm_marks != change.token:
        return JSONResponse({"match_id": video.match_id, "warnings": change.warnings(), "confirm": change.token},
                            headers={"Cache-Control": "no-store"})
    video.label = label.strip()[:100]
    services.set_content(db, video, content)
    db.commit()
    return JSONResponse({"match_id": video.match_id})


def _content_kind(content: str | None) -> str:
    declared = services.declared_periods(content)
    return "full" if declared is None else declared[0] if len(declared) == 1 else "multi"


@router.post("/videos/{video_id}/delete")
def delete_video(db: Session = Depends(get_db), video: Video = Depends(get_video),
                 user: User = require(permissions.can_delete_video, get_video)):
    archive.refuse_frozen(db, video)
    db.delete(video)
    db.commit()
    services.remove_video_files(video)
    return Response(status_code=204)


def _playable(video: Video) -> bool:
    return video.status == "ready" and video.purged_at is None and bool(video.proxy_path)


def _require_playable(video: Video) -> None:
    if video.purged_at is not None:
        raise HTTPException(409, "Pełne nagranie zostało usunięte — nie można dodawać znaczników")
    if not _playable(video):
        raise HTTPException(409, "Wersja robocza nie jest jeszcze gotowa")


def _periods(video: Video) -> list[dict]:
    marks = {mk.period: mk for mk in video.marks}
    required = set(services.required_periods(video.content))
    return [{"period": p, "required": p in required, "mark": mark_json(marks[p]) if p in marks else None}
            for p in services.allowed_periods(video.content)]


def _state(video: Video, user: User, *, shared: bool = False) -> dict:
    """`shared` is set for a viewer from another organization, who may only watch; their writes never get here."""
    db = object_session(video)
    writable = not shared and archive.writable(db, video)
    # One question for the whole recording; only a recording with such rows is asked clip by clip.
    unbound, thawed = sharing.may_delete(user, video), not archive.frozen_rows(db, video)
    return {
        "shared": shared,
        "video_id": video.id,
        "name": video.display_name,
        "match_id": video.match_id,
        "match_title": video.match.title,
        "playable": _playable(video),
        "can_mark": writable and can_upload_video(user, video),
        "can_clip": writable and can_manage_video_clips(user, video),
        "can_range": writable and config.ENABLE_V2_FEATURES and can_manage_video_clips(user, video),
        "quick_cut": {"before": config.DEFAULT_MARGIN_BEFORE, "after": config.DEFAULT_MARGIN_AFTER},
        "can_download": not shared and can_download_recording(user, video),
        "duration": video.duration,
        "fps": video.fps or 25,
        "content_label": services.content_label(video.content),
        "single_period": len(services.allowed_periods(video.content)) == 1,
        "marks": [mark_json(mk) for mk in sorted(video.marks, key=lambda x: x.time_sec)],
        "periods": _periods(video),
        # nothing to ask for where marks cannot be set
        "missing_periods": services.missing_periods(video.content, (mk.period for mk in video.marks))
        if writable else [],
        "clips": [{**clip_json(c), "mine": c.author_id == user.id,
                   "can_delete": writable and _can_delete_marker(user, c, rows_free=unbound)
                   and (thawed or not archive.frozen_rows(db, c))}
                  for c in sorted(video.clips, key=lambda x: x.time_sec)],
        "next_period": services.next_period(video.marks, video.content) if writable else None,
    }


def _can_delete_marker(user: User, clip: Clip, *, rows_free: bool = False) -> bool:
    return (not clip.match.standalone and permissions.can_delete_clip(user, clip, rows_free=rows_free)
            and permissions.can_manage_clips(user, clip.match))


@router.get("/api/videos/{video_id}/state")
def video_state(video: Video = Depends(get_video), user: User = require(permissions.can_view),
                context: int | None = Depends(current_workspace)):
    return _state(video, user, shared=sharing.is_shared(video.match, context))


class MarkIn(BaseModel):
    time_sec: float
    period: str | None = None


@router.post("/api/videos/{video_id}/marks")
def set_mark(body: MarkIn, db: Session = Depends(get_db), video: Video = Depends(get_video),
             user: User = require(can_upload_video, get_video)):
    _require_playable(video)
    period = body.period or services.next_period(video.marks, video.content)
    if period is None:
        raise HTTPException(422, "Wszystkie kwarty mają już znaczniki — wskaż kwartę, której początek "
                                 "chcesz ustawić ponownie.")
    time_sec = max(0.0, body.time_sec)
    try:
        services.check_period_mark(video.content, video.marks, period, time_sec, video.duration)
    except services.PeriodMarkError as exc:
        raise HTTPException(422, str(exc)) from None
    mark = next((mk for mk in video.marks if mk.period == period), None)
    if mark is None:
        video.marks.append(PeriodMark(video_id=video.id, period=period, time_sec=time_sec))
    else:
        mark.time_sec = time_sec
    db.commit()
    db.refresh(video)
    watch.notify_markers_changed(video.id)
    return {"period": period, **_state(video, user)}


@router.delete("/api/marks/{mark_id}")
def delete_mark(db: Session = Depends(get_db), mark: PeriodMark = Depends(get_mark),
                user: User = require(lambda u, mk: can_upload_video(u, mk.video), get_mark)):
    video = mark.video
    _require_playable(video)  # after the full recording is removed, quarter markers are frozen
    if services.allowed_periods(video.content) == [mark.period]:
        raise HTTPException(409, "Plik z jedną kwartą zawsze ma znacznik początku — przesuń go "
                                 "(Ustaw tutaj) zamiast usuwać.")
    db.delete(mark)
    db.commit()
    db.refresh(video)
    watch.notify_markers_changed(video.id)
    return _state(video, user)


class MarkerIn(BaseModel):
    time_sec: float


class ClipRangeIn(BaseModel):
    start: FiniteFloat
    end: FiniteFloat


def _range_margins(body: ClipRangeIn, video: Video, time_sec: float) -> tuple[float, float]:
    if body.start < 0 or body.end - body.start < 0.5 or (video.duration is not None and body.end > video.duration + 0.001):
        raise HTTPException(422, "Zakres klipu musi mieścić się w nagraniu i trwać co najmniej 0,5 s.")
    if not body.start <= time_sec <= body.end:
        raise HTTPException(422, "Znacznik musi znajdować się w zakresie klipu.")
    before, after = time_sec - body.start, body.end - time_sec
    if max(before, after) > config.MAX_MARGIN:
        raise HTTPException(422, f"Od znacznika do granicy klipu może być najwyżej {config.MAX_MARGIN:g} s.")
    return before, after


@v2_router.post("/api/videos/{video_id}/clips", status_code=201)
def cut_range(body: ClipRangeIn, db: Session = Depends(get_db), video: Video = Depends(get_video),
              user: User = require(can_manage_video_clips, get_video)):
    _require_playable(video)
    midpoint = (body.start + body.end) / 2
    before, after = _range_margins(body, video, midpoint)
    with services.MARKER_LOCK:  # same double-click guard as a marker
        if services.recent_clip(db, video, user) is not None:
            raise HTTPException(429, "Poczekaj chwilę przed dodaniem kolejnego klipu.")
        clip = services.create_clip(db, video, user, time_sec=midpoint, margin_before=before, margin_after=after)
        db.commit()
    watch.notify_markers_changed(video.id)
    return {"clip_id": clip.id, **_state(video, user)}


@v2_router.post("/api/clips/{clip_id}/range", status_code=204)
def adjust_range(body: ClipRangeIn, db: Session = Depends(get_db), clip: Clip = Depends(get_clip),
                 user: User = require(via_match(permissions.can_manage_clips), get_clip)):
    _require_playable(clip.video)
    clip.margin_before, clip.margin_after = _range_margins(body, clip.video, clip.time_sec)
    services.queue_cut(db, clip)
    db.commit()
    watch.notify_markers_changed(clip.video_id)
    return Response(status_code=204)


@router.post("/api/videos/{video_id}/markers")
def add_marker(body: MarkerIn, db: Session = Depends(get_db), video: Video = Depends(get_video),
               user: User = require(can_manage_video_clips, get_video)):
    """A marker at the current time = an undescribed clip (15 s margin on each side, cut queued). A
    second marker by the same author within a second is ignored (`created: false`).
    """
    _require_playable(video)
    clip, created = services.add_marker(db, video, user, body.time_sec)
    db.refresh(video)
    if created:
        watch.notify_markers_changed(video.id)
    return {"marker": clip_json(clip), "created": created, **_state(video, user)}


@router.post("/api/videos/{video_id}/markers/undo")
def undo_marker(db: Session = Depends(get_db), video: Video = Depends(get_video),
                user: User = require(can_manage_video_clips, get_video)):
    _require_playable(video)
    last = services.undoable_marker(db, video, user)
    if last is not None:
        if not sharing.may_delete(user, last):
            raise HTTPException(403, "Brak uprawnień do tej operacji")
        archive.refuse_frozen(db, last)
    clip = services.undo_marker(db, video, user)
    if clip is None:
        raise HTTPException(404, "Nie masz nieopisanego znacznika do cofnięcia")
    db.refresh(video)
    watch.notify_markers_changed(video.id)
    return {"removed": clip.id, "time_sec": clip.time_sec, **_state(video, user)}


@router.delete("/api/clips/{clip_id}")
def delete_marker(confirm: bool = False, db: Session = Depends(get_db), clip: Clip = Depends(get_clip),
                  user: User = require(_can_delete_marker, get_clip)):
    """A described clip needs confirmation (`?confirm=true`)."""
    if clip.is_described and not confirm:
        raise HTTPException(409, "Klip jest już opisany — potwierdź usunięcie")
    video = clip.video
    archive.refuse_frozen(db, clip)
    db.delete(clip)
    db.commit()
    services.remove_clip_files(clip)
    db.refresh(video)
    watch.notify_markers_changed(video.id)
    return _state(video, user)


class QuickClipIn(BaseModel):
    time_sec: float
    text: str = ""


@router.post("/api/videos/{video_id}/quick-clip")
def quick_clip(body: QuickClipIn, db: Session = Depends(get_db), video: Video = Depends(get_video),
               user: User = require(can_manage_video_clips, get_video)):
    _require_playable(video)
    time_sec = services.clamp_time(body.time_sec, video.duration)
    clock = format_clock(time_sec)
    line = parse_notes(f"{clock} {body.text}", services.referee_defs(video.match),
                       services.category_defs(db))[0]
    category = services.category_by_name(db, line.category)
    clip = services.create_clip(
        db, video, user, time_sec=time_sec, official_id=line.referee_id,
        category_id=category.id if category else None,
        description=line.description)  # only the remainder: no time, referee or category (they are separate fields)
    db.commit()
    watch.notify_markers_changed(video.id)
    return {"clip": clip_json(clip), "warnings": line.warnings, **_state(video, user)}


def _notes_limit(text: str) -> None:
    try:
        services.clean_notes(text)
    except services.NotesTooLong as exc:
        raise HTTPException(413, str(exc)) from None


def _rows_json(rows) -> list[dict]:
    return [
        {"line_no": r.line_no, "raw": r.raw, "time_sec": r.time_sec, "clock": format_clock(r.time_sec),
         "official_id": r.referee_id, "official": r.referee_name, "category": r.category,
         "description": r.description, "warnings": r.warnings, "ok": r.ok}
        for r in rows
    ]


@router.post("/api/videos/{video_id}/notes/parse")
def notes_parse_api(payload: dict, db: Session = Depends(get_db), video: Video = Depends(get_video),
                    user: User = require(can_manage_video_clips, get_video)):
    text = str(payload.get("text", ""))
    _notes_limit(text)
    return _rows_json(services.parse_for_match(db, video.match, text))


class NotesPreviewIn(BaseModel):
    text: str = ""


@router.post("/api/videos/{video_id}/notes/preview")
def notes_preview_json(payload: NotesPreviewIn, db: Session = Depends(get_db), video: Video = Depends(get_video),
                       user: User = require(can_manage_video_clips, get_video)):
    _require_playable(video)
    _notes_limit(payload.text)
    rows = services.parse_for_match(db, video.match, payload.text)
    categories = services.active_categories(db)
    return {
        "rows": [{**item, "in_range": item["time_sec"] is not None
                  and (not video.duration or item["time_sec"] <= video.duration)}
                 for item in _rows_json(rows)],
        "officials": [{"value": str(o.id), "label": o.label} for o in video.match.officials],
        "categories": [{"value": str(c.id), "label": c.name} for c in categories],
        "category_ids": {c.name: str(c.id) for c in categories},
    }


@router.post("/api/matches/{match_id}/notes/parse")
def match_notes_parse(payload: dict, db: Session = Depends(get_db), match: Match = Depends(get_match),
                      user: User = require(permissions.can_manage_clips, get_match)):
    """The recording length is not known yet, so "moment outside the recording" only shows up after
    conversion.
    """
    text = str(payload.get("text", ""))
    _notes_limit(text)
    return _rows_json(services.parse_for_match(db, match, text))


@router.post("/videos/{video_id}/notes/commit")
async def notes_commit(request: Request, db: Session = Depends(get_db),
                       video: Video = Depends(get_video),
                       user: User = require(can_manage_video_clips, get_video)):
    _require_playable(video)
    form = await request.form()
    valid_officials = {o.id for o in video.match.officials}
    valid_categories = set(db.scalars(select(Category.id).where(Category.is_active.is_(True))))
    created = skipped = 0
    count = str(form.get("count", "0"))
    if not count.isascii() or not count.isdecimal() or len(count) > 6 or int(count) > config.NOTES_MAX_LINES:
        raise HTTPException(422, "Nieprawidłowa liczba notatek")
    for i in range(int(count)):
        if not form.get(f"include_{i}"):
            continue
        time_sec = parse_time(str(form.get(f"time_{i}", "")))
        if time_sec is None or (video.duration and time_sec > video.duration):
            skipped += 1
            continue
        official_raw = str(form.get(f"referee_{i}", ""))
        official_id = int(official_raw) if official_raw.isdigit() and int(official_raw) in valid_officials else None
        category_raw = str(form.get(f"category_{i}", ""))
        category_id = int(category_raw) if category_raw.isdigit() and int(category_raw) in valid_categories else None
        services.create_clip(db, video, user, time_sec=time_sec, official_id=official_id,
                             category_id=category_id, description=str(form.get(f"desc_{i}", "")).strip())
        created += 1
    db.commit()
    if created:
        watch.notify_markers_changed(video.id)
    return JSONResponse({"created": created, "skipped": skipped})
