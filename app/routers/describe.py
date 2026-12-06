"""Saving a description is `POST /clips/{id}/update?context=describe` (app/routers/clips.py), which
returns here via `render_screen`.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from app import leagues, permissions, services, standalone, tags
from app.auth import require
from app.db import get_db
from app.loaders import get_match
from app.models import CLIP_STATUSES, Clip, Match, User
from app.storage import storage
from app.textutil import format_clock
from app.web import render

router = APIRouter()

PROPOSAL_NOTE = "Wartości wstępne pochodzą z notatek — sprawdź je i zatwierdź albo popraw."


def scope_video(match: Match, video_id: int | None):
    return next((v for v in match.videos if v.id == video_id), None)


def form_values(clip: Clip) -> dict:
    return {**(standalone.form_values(clip) if clip.match.standalone else {}), "official": "team" if clip.whole_team else str(clip.official_id or ""),
            "tag_ids": [str(t.id) for t in clip.tags],
            "category_id": str(clip.category_id or ""),
            "custom_category": clip.custom_category or "",
            "description": clip.description or ""}


def tag_data(tag) -> dict:
    return {"id": tag.id, "code": tag.code, "name": tag.name}


def editor_data(db: Session, clip: Clip, user: User) -> dict:
    """`tags` is None where the form would not show the tag chips (no right to tag or an empty dictionary): the
    client then leaves out `tags_form` and the clip keeps its tags. `header` is the league / function / referee
    block of a clip without a match, shown to those who may edit it.
    """
    blocker = services.describe_block(clip)
    choices = tags.ordered(db) if permissions.can_tag_clip(user, clip) else []
    header = None
    if clip.match.standalone and permissions.can_edit_standalone_clip(user, clip):
        levels, extra = leagues.match_form_choices(db, clip.match.level)
        header = {
            "levels": [{"value": level, "label": level} for level in levels]
                      + ([{"value": extra, "label": f"{extra} (nieaktywna)"}] if extra else []),
            "functions": [{"value": key, "label": label} for key, label in standalone.FUNCTIONS.items()],
            "referees": [{"value": str(u.id), "label": u.name} for u in services.referee_candidates(db)],
        }
    return {
        "values": form_values(clip),
        "blocker": {"message": blocker.message, "video_id": clip.video_id if blocker.url else None} if blocker else None,
        "officials": [{"value": str(o.id), "label": o.label} for o in clip.match.officials],
        "categories": [{"value": str(c.id), "label": c.name, "custom": c.is_custom}
                       for c in services.categories_for(db, clip)],
        "standalone": clip.match.standalone,
        "header": header,
        "tags": [{**tag_data(t), "description": t.description} for t in choices] or None,
    }


def preview_of(clip: Clip) -> dict:
    """While the clip is queued, previews the draft from start to clip end (describe.js stops it at the
    end).
    """
    if clip.status == "cut" and clip.clip_path and storage.exists(clip.clip_path):
        return {"kind": "file", "src": f"/clips/{clip.id}/file?v={clip.clip_version}"}
    video = clip.video
    if (clip.status in ("new", "queued") and video.status == "ready" and video.purged_at is None
            and video.proxy_path):
        start, end = services.clip_range(clip)
        return {"kind": "draft", "src": f"/videos/{video.id}/stream", "start": start, "end": end}
    return {"kind": "none"}


def queue_item(clip: Clip, many_videos: bool) -> dict:
    blocked = services.describe_block(clip) is not None
    return {
        "id": clip.id, "time": format_clock(clip.time_sec),
        "period": "kwarta nieustalona" if blocked else services.period_short(clip.video.marks, clip.time_sec),
        "blocked": blocked, "video": clip.video.display_name if many_videos else None,
        "author": clip.author.name if clip.author else None,
        "status": clip.status, "status_label": CLIP_STATUSES.get(clip.status, clip.status),
        "proposal": services.is_proposal(clip),
    }


def cut_problem(clip: Clip) -> dict | None:
    if clip.status != "error":
        return None
    video = clip.video
    if "poza nagraniem" in (clip.error or ""):
        return {"message": f"Moment poza nagraniem: znacznik {format_clock(clip.time_sec)} wypada po końcu nagrania, "
                           "więc klipu nie da się wyciąć. Usuń ten znacznik.", "can_recut": False}
    if video.purged_at is not None or video.status != "ready" or not video.proxy_path:
        return {"message": "Nie udało się wyciąć klipu, a pełnego nagrania nie ma już na serwerze, "
                           "więc nie da się go wyciąć ponownie.", "can_recut": False}
    return {"message": f"Nie udało się wyciąć klipu: {clip.error or 'nieznany błąd'}", "can_recut": True}


def render_screen(request: Request, db: Session, match: Match, *, clip_id: int | None = None,
                  video_id: int | None = None, values: dict | None = None, error: str | None = None,
                  status_code: int = 200):
    video = scope_video(match, video_id)
    queue = services.undescribed_queue(db, match.id, video.id if video else None)
    current = next((c for c in queue if c.id == clip_id), None)
    if current is None and clip_id is not None:
        extra = db.get(Clip, clip_id)
        current = extra if extra is not None and extra.match_id == match.id else None
    if current is None and queue:
        current = queue[0]
    in_queue = current is not None and any(c.id == current.id for c in queue)
    position = [c.id for c in queue].index(current.id) + 1 if in_queue else None
    next_clip = services.next_in_queue(queue, current) if current is not None else None
    if request.headers.get("accept") == "application/json":
        many_videos = len(match.videos) > 1
        return JSONResponse({
            "match": {"id": match.id, "title": match.title}, "length": len(queue), "position": position,
            "next_id": next_clip.id if next_clip else None,
            "recordings": [{"value": str(v.id), "label": v.display_name} for v in match.videos],
            "players": [{"value": str(v.id), "label": v.display_name} for v in match.videos
                        if v.status == "ready" and v.purged_at is None],
            "scope": {"id": video.id, "label": video.display_name} if video else None,
            "queue": [queue_item(c, many_videos) for c in queue],
            "current": {
                "id": current.id, "time": format_clock(current.time_sec), "editor": editor_data(db, current, request.state.user),
                "video_id": current.video_id, "video": current.video.display_name if many_videos else None,
                "period": None if current.match.standalone else services.period_label(current.video.marks, current.time_sec),
                "can_delete": permissions.can_delete_clip(request.state.user, current),
                "preview": preview_of(current), "problem": cut_problem(current),
                "proposal": PROPOSAL_NOTE if services.is_proposal(current) else "",
            } if current else None,
        }, headers={"Cache-Control": "no-store"})
    return render(
        request, "describe.html", status_code=status_code, match=match, scope=video,
        scope_q=f"&video_id={video.id}" if video else "", queue=queue, current=current,
        position=position, next_clip=next_clip, preview=preview_of(current) if current else None,
        problem=cut_problem(current) if current else None,
        blocker=services.describe_block(current) if current else None,
        proposal=services.is_proposal(current) if current else False, proposal_note=PROPOSAL_NOTE,
        values=values if values is not None else (form_values(current) if current else {}),
        error=error, categories=services.categories_for(db, current) if current else [],
        tag_choices=tags.ordered(db) if current and permissions.can_tag_clip(request.state.user, current) else [],
        many_videos=len(match.videos) > 1)


@router.get("/matches/{match_id}/describe")
def describe_screen(request: Request, clip: int | None = None, video_id: int | None = None,
                    match: Match = Depends(get_match), db: Session = Depends(get_db),
                    user: User = require(permissions.can_manage_clips, get_match)):
    return render_screen(request, db, match, clip_id=clip, video_id=video_id)
