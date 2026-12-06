from __future__ import annotations

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import Response
from sqlalchemy.orm import Session

from app import clip_list, feedback, leagues, permissions, services, share, standalone, tags, training_sets
from app.auth import require, via_match
from app.db import get_db
from app.loaders import get_clip
from app.models import Clip, User
from app.routers import describe
from app.storage import storage
from app.web import comment_context, file_response, is_htmx, render

router = APIRouter()


def render_clip(request: Request, db: Session, clip: Clip, f: clip_list.ClipFilters, *,
                values: dict | None = None, error: str | None = None, status_code: int = 200, **extra):
    """`f` are the filters the user came from (previous/next clip is computed from them; the current
    clip need not match). HTMX refreshes of the clip section need no ratings or comments, so those
    are not loaded.
    """
    partial = is_htmx(request)
    own = clip.match.standalone
    previous, following = (None, None) if own else services.neighbours(
        clip_list.select_clips(db, f, match_id=clip.match_id), clip)
    nav = f.query(scope=False)
    user = request.state.user
    full_video = (not own and clip.video.purged_at is None and clip.video.status == "ready"
                  and bool(clip.video.proxy_path))
    header = None
    if own and permissions.can_edit_standalone_clip(user, clip):
        header = {"levels": leagues.match_form_choices(db, clip.match.level),
                  "referees": services.referee_candidates(db), "functions": standalone.FUNCTIONS}
    return render(
        request, "clip_detail.html", status_code=status_code, c=clip,
        filename=services.clip_filename(clip, with_tags=True),
        tag_choices=tags.ordered(db) if permissions.can_tag_clip(user, clip) else [],
        categories=services.categories_for(db, clip), busy=clip.status in ("new", "queued"),
        previous=previous, following=following, nav=nav, nav_q=f"?{nav}" if nav else "",
        full_video=full_video, problem=describe.cut_problem(clip),
        share_links=share.active_links(db, clip.id) if permissions.can_share_clip(user, clip) else None,
        blocker=services.describe_block(clip), error=error,
        set_choices=training_sets.choices_for(db, clip) if permissions.can_edit_set(user) and not partial else None,
        values=values if values is not None else describe.form_values(clip),
        header=header, convert_percent=convert_percent(clip) if own else None,
        ratings=None if partial else feedback.ratings_of(db, clip),
        **comment_context(request, db, clip_id=clip.id), **extra)


def convert_percent(clip: Clip) -> int | None:
    """How far the conversion of a clip without a match is; None once it is not running."""
    job = clip.video.latest_job
    if clip.status == "cut" or job is None or job.status != "running":
        return None
    return int(min(max(job.progress, 0), 1) * 100)


@router.post("/clips/{clip_id}/update")
def clip_update(db: Session = Depends(get_db), clip: Clip = Depends(get_clip),
                user: User = require(permissions.can_describe_clip, get_clip),
                official: str = Form(""), category_id: str = Form(""),
                custom_category: str = Form(""), description: str = Form(""),
                tags_form: str = Form(""), tag_ids: list[str] = Form(default=[]),
                league: str = Form(""), function: str = Form(""), referee_user: str = Form(""),
                referee_name: str = Form("")):
    """`tags_form` says the form carried the tag chips: without it (a client that does not show them, or a
    referee who may describe but not tag) the clip's tags stay as they are.
    """
    try:
        if clip.match.standalone:
            header = permissions.can_edit_standalone_clip(user, clip)
            standalone.update_clip(
                db, clip, user, {"league": league, "function": function, "referee_user": referee_user,
                                 "referee_name": referee_name, "category_id": category_id,
                                 "custom_category": custom_category, "description": description},
                edit_header=header)
        else:
            services.describe_clip(db, clip, user, official=official, category_id=category_id,
                                   custom_category=custom_category, description=description)
        if tags_form and permissions.can_tag_clip(user, clip):
            tags.assign(db, clip, tag_ids)
    except (services.ClipDescribeError, standalone.StandaloneError) as exc:
        db.rollback()
        raise HTTPException(exc.status_code, str(exc)) from exc
    db.commit()
    return Response(status_code=204)


@router.post("/clips/{clip_id}/recut")
def clip_recut(db: Session = Depends(get_db), clip: Clip = Depends(get_clip),
               user: User = require(via_match(permissions.can_manage_clips), get_clip)):
    video = clip.video
    if video.purged_at is not None or video.status != "ready" or not video.proxy_path:
        raise HTTPException(409, "Pełnego nagrania nie ma już na serwerze — klipu nie da się wyciąć ponownie")
    services.queue_cut(db, clip)
    db.commit()
    return Response(status_code=204)


@router.post("/clips/{clip_id}/delete")
def clip_delete(db: Session = Depends(get_db), clip: Clip = Depends(get_clip),
                user: User = require(permissions.can_delete_clip, get_clip)):
    if clip.match.standalone:
        standalone.delete_clip(db, clip)
    else:
        services.remove_clip_files(clip)
        db.delete(clip)
        db.commit()
    return Response(status_code=204)


def _clip_file(clip: Clip, download: bool):
    if not clip.clip_path or not storage.exists(clip.clip_path):
        raise HTTPException(404, "Klip nie jest jeszcze wycięty")
    return file_response(storage.local_path(clip.clip_path),
                         download_name=services.clip_filename(clip, with_tags=True) if download else None)


@router.get("/clips/{clip_id}/file")
def clip_file(clip: Clip = Depends(get_clip), user: User = require(permissions.can_view)):
    return _clip_file(clip, download=False)


@router.get("/clips/{clip_id}/download")
def clip_download(clip: Clip = Depends(get_clip), user: User = require(permissions.can_view)):
    return _clip_file(clip, download=True)
