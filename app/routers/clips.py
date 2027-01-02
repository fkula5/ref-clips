from __future__ import annotations

from fastapi import APIRouter, Depends, Form, HTTPException
from fastapi.responses import Response
from sqlalchemy.orm import Session

from app import archive, permissions, services, standalone, tags
from app.auth import require, via_match
from app.db import get_db
from app.loaders import get_clip
from app.models import Clip, User
from app.storage import storage
from app.web import file_response

router = APIRouter()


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
    archive.refuse_frozen(db, clip)
    if clip.match.standalone:
        standalone.delete_clip(db, clip)
    else:
        db.delete(clip)
        db.commit()
        services.remove_clip_files(clip)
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
