"""Every member of a workspace views its sets; its coaches and admins edit every one of them, so each mutating
route is `require(permissions.can_edit_set, get_training_set)`.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from app import archive, permissions, share, training_sets, workspaces
from app.auth import require
from app.db import get_db
from app.loaders import clip_set_workspace, creation_workspace, current_workspace, get_clip, get_training_set
from app.models import Clip, TrainingSet, User
from app.pagination import parse_page
from app.storage import storage
from app.training_sets import SetError
from app.web import file_response

router = APIRouter()


def _summary(training_set: TrainingSet) -> dict:
    return {"id": training_set.id, "name": training_set.name, "description": training_set.description,
            "show_names": training_set.show_names,
            "groups": [{"id": pin.group_id, "name": pin.group.name} for pin in training_set.pins
                       if pin.group.workspace_id == training_set.workspace_id]}


def _result(**data):
    return JSONResponse(data or {"saved": True}, headers={"Cache-Control": "no-store"})


def _item_data(item, training_set: TrainingSet) -> dict:
    clip = item.clip
    return {
        "id": clip.id, "match": clip.match.title, "level": clip.match.level,
        "official": training_sets.official_text(clip, training_set.show_names),
        "category": clip.category_label, "note": item.note,
        "tags": [{"id": tag.id, "code": tag.code, "name": tag.name} for tag in clip.tags],
        "standalone": clip.match.standalone,
    }


@router.get("/sets")
def set_list(request: Request, db: Session = Depends(get_db), user: User = require(permissions.can_view),
             workspace_id: int | None = Depends(current_workspace)):
    rows, pager = training_sets.list_sets(db, workspace_id, parse_page(request.query_params.get("page")))
    return JSONResponse({
        "items": [{**_summary(row.training_set), "clips": row.clips} for row in rows],
        "page": pager.page, "pages": pager.pages,
        "can_edit": not archive.is_archived(db, workspace_id) and permissions.can_create_set(user, workspace_id),
    }, headers={"Cache-Control": "no-store"})


@router.post("/sets")
def create_set(db: Session = Depends(get_db), user: User = require(permissions.can_create_set, creation_workspace),
               workspace_id: int = Depends(creation_workspace), name: str = Form(""), description: str = Form("")):
    try:
        training_set = training_sets.create_set(db, user, name, description, workspace_id)
    except SetError as exc:
        db.rollback()
        raise HTTPException(exc.status_code, str(exc)) from exc
    db.commit()
    response = _result(id=training_set.id)
    response.headers["Location"] = f"/sets/{training_set.id}"  # the audit log takes the new set from it
    return response


@router.get("/sets/{set_id}")
def set_detail(db: Session = Depends(get_db),
               training_set: TrainingSet = Depends(get_training_set), user: User = require(permissions.can_view)):
    editing = archive.writable(db, training_set) and permissions.can_edit_set(user, training_set)
    return JSONResponse({
        **_summary(training_set), "can_edit": editing,
        "items": [_item_data(item, training_set) for item in training_sets.items_of(db, training_set)],
        "group_choices": [{"value": str(group.id), "label": group.name}
                          for group in training_sets.unpinned_groups(db, training_set)] if editing else [],
    }, headers={"Cache-Control": "no-store"})


@router.get("/sets/{set_id}/clips/{clip_id}")
def set_clip(request: Request, clip_id: int, db: Session = Depends(get_db),
             training_set: TrainingSet = Depends(get_training_set), user: User = require(permissions.can_view)):
    items = training_sets.items_of(db, training_set)
    index = training_sets.locate(items, clip_id)
    if index is None or not workspaces.can_access(db, user, items[index].clip):
        raise HTTPException(404, "Tego klipu nie ma w zestawie")
    item = items[index]
    clip = item.clip
    return JSONResponse({
        **_item_data(item, training_set), "set_id": training_set.id, "set_name": training_set.name,
        "index": index + 1, "total": len(items), "previous": items[index - 1].clip_id if index else None,
        "next": items[index + 1].clip_id if index + 1 < len(items) else None,
        "can_edit": archive.writable(db, training_set) and permissions.can_edit_set(user, training_set),
        "description": clip.description,
        "stream": f"/clips/{clip.id}/file?v={clip.clip_version}" if share.has_file(clip) else None,
    }, headers={"Cache-Control": "no-store"})


@router.get("/sets/{set_id}/clips/{clip_id}/download")
def set_clip_download(clip_id: int, db: Session = Depends(get_db),
                      training_set: TrainingSet = Depends(get_training_set),
                      user: User = require(permissions.can_view)):
    """The file name follows the set's name setting, so hidden names never reach a downloaded file."""
    item = training_sets.item_of(db, user, training_set, clip_id)
    if item is None:
        raise HTTPException(404, "Tego klipu nie ma w zestawie")
    clip = item.clip
    if not clip.clip_path or not storage.exists(clip.clip_path):
        raise HTTPException(404, "Klip nie jest jeszcze wycięty")
    return file_response(storage.local_path(clip.clip_path), download_name=training_sets.filename(clip, training_set))


@router.post("/sets/{set_id}/edit")
def update_set(db: Session = Depends(get_db),
               training_set: TrainingSet = Depends(get_training_set),
               user: User = require(permissions.can_edit_set, get_training_set),
               name: str = Form(""), description: str = Form(""), show_names: str = Form("")):
    try:
        training_sets.update_set(db, training_set, name, description, show_names == "1")
    except SetError as exc:
        db.rollback()
        raise HTTPException(exc.status_code, str(exc)) from exc
    return _result(id=training_set.id)


@router.post("/sets/{set_id}/delete")
def delete_set(db: Session = Depends(get_db), training_set: TrainingSet = Depends(get_training_set),
               user: User = require(permissions.can_edit_set, get_training_set)):
    training_sets.delete_set(db, training_set)
    return _result()


@router.post("/sets/{set_id}/clips/{clip_id}/note")
def save_note(clip_id: int, db: Session = Depends(get_db),
              training_set: TrainingSet = Depends(get_training_set),
              user: User = require(permissions.can_edit_set, get_training_set),
              note: str = Form("")):
    try:
        training_sets.set_note(db, user, training_set, clip_id, note)
    except SetError as exc:
        db.rollback()
        raise HTTPException(exc.status_code, str(exc)) from None
    return _result()


@router.post("/sets/{set_id}/clips/{clip_id}/move")
def move_clip(*, clip_id: int, db: Session = Depends(get_db),
              training_set: TrainingSet = Depends(get_training_set),
              user: User = require(permissions.can_edit_set, get_training_set),
              direction: str = Form("")):
    try:
        training_sets.move_clip(db, user, training_set, clip_id, direction)
    except SetError as exc:
        db.rollback()
        raise HTTPException(exc.status_code, str(exc)) from None
    return _result()


@router.post("/sets/{set_id}/clips/{clip_id}/remove")
def remove_clip(*, clip_id: int, db: Session = Depends(get_db),
                training_set: TrainingSet = Depends(get_training_set),
                user: User = require(permissions.can_edit_set, get_training_set)):
    try:
        training_sets.remove_clip(db, user, training_set, clip_id)
    except SetError as exc:
        db.rollback()
        raise HTTPException(exc.status_code, str(exc)) from None
    return _result()


@router.post("/sets/{set_id}/groups")
def pin_to_group(db: Session = Depends(get_db),
                 training_set: TrainingSet = Depends(get_training_set),
                 user: User = require(permissions.can_edit_set, get_training_set),
                 group_id: str = Form("")):
    try:
        training_sets.pin(db, user, training_set, group_id)
    except SetError as exc:
        db.rollback()
        raise HTTPException(exc.status_code, str(exc)) from exc
    return _result()


@router.post("/sets/{set_id}/groups/{group_id}/unpin")
def unpin_from_group(*, group_id: int, db: Session = Depends(get_db),
                     training_set: TrainingSet = Depends(get_training_set),
                     user: User = require(permissions.can_edit_set, get_training_set)):
    try:
        training_sets.unpin(db, user, training_set, group_id)
    except SetError as exc:
        db.rollback()
        raise HTTPException(exc.status_code, str(exc)) from None
    return _result()


@router.post("/clips/{clip_id}/sets")
def add_clip_to_set(db: Session = Depends(get_db), clip: Clip = Depends(get_clip),
                    user: User = require(permissions.can_create_set, clip_set_workspace),
                    workspace_id: int = Depends(clip_set_workspace),
                    set_id: str = Form(""), new_name: str = Form("")):
    try:
        training_set = training_sets.add_clip_to(db, user, clip, set_id, new_name, workspace_id)
    except SetError as exc:
        db.rollback()
        raise HTTPException(exc.status_code, str(exc)) from exc
    return _result(id=training_set.id)
