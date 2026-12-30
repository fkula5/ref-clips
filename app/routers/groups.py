"""A group's page is answered with 404 to anyone who may not see it, so its referee list is not revealed
to coaches who do not lead it. Members who are not coaches only get the list of their own groups.
"""
from __future__ import annotations

from collections.abc import Callable

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from app import archive, groups, permissions, training_sets, workspaces
from app.auth import current_user, require
from app.db import get_db
from app.loaders import creation_workspace, current_workspace
from app.groups import GroupError
from app.models import TrainingGroup, User
from app.pagination import parse_page
from app.textutil import format_clock
from app.timeutil import local
from app.web import mark_seen

router = APIRouter(prefix="/groups")

NOT_FOUND = "Nie ma takiej grupy"


def _summary(group: TrainingGroup) -> dict:
    return {"id": group.id, "name": group.name, "description": group.description}


def _pins(rows) -> list[dict]:
    return [{"id": row.training_set.id, "name": row.training_set.name, "clips": row.clips} for row in rows]


def _result(**data):
    return JSONResponse(data or {"saved": True}, headers={"Cache-Control": "no-store"})


def group_for(check: Callable[[User, TrainingGroup], bool]):
    """404 when the user may not view the group or it does not exist; 403 only when `check` is stricter
    than viewing.
    """
    def dependency(group_id: int, db: Session = Depends(get_db),
                   user: User = Depends(current_user)) -> TrainingGroup:
        group = workspaces.get(db, user, TrainingGroup, group_id)
        if group is None or not permissions.can_view_group(user, group):
            raise HTTPException(404, NOT_FOUND)
        if not check(user, group):
            raise HTTPException(403, "Brak uprawnień do tej operacji")
        return group
    return Depends(dependency)


def group_data(request: Request, db: Session, group: TrainingGroup, days: int):
    user = request.state.user
    managing = archive.writable(db, group) and permissions.can_manage_group(user, group)
    return JSONResponse({
        **_summary(group), "can_manage": managing, "days": days, "periods": groups.PERIOD_CHOICES,
        "review_count": groups.review_count(db, group, user.id),
        "pinned": _pins(training_sets.pinned_sets(db, [group.id]).get(group.id, [])),
        "activity": [{"id": row.user.id, "name": row.user.name, "recordings": row.recordings,
                      "markers": row.markers, "described": row.described, "last": local(row.last)}
                     for row in groups.activity(db, group, days)],
        "coaches": [{"id": member.user_id, "name": member.user.name} for member in group.coaches],
        "candidates": {
            role: [{"value": str(candidate.id), "label": candidate.name}
                   for candidate in groups.candidates(db, group, role)] if managing else []
            for role in ("referee", "coach")
        },
    }, headers={"Cache-Control": "no-store"})


@router.get("")
def group_list(request: Request, db: Session = Depends(get_db),
               user: User = require(permissions.can_see_my_groups),
               workspace_id: int | None = Depends(current_workspace)):
    items = groups.groups_of(db, user, workspace_id)
    mark_seen(request, db, group_ids=[g.id for g in items])
    pinned = training_sets.pinned_sets(db, [g.id for g in items])
    return JSONResponse({
        "can_create": not archive.is_archived(db, workspace_id) and permissions.can_create_group(user, workspace_id),
        "items": [{**_summary(g), "viewable": permissions.can_view_group(user, g),
                   "pinned": _pins(pinned.get(g.id, []))} for g in items],
    }, headers={"Cache-Control": "no-store"})


@router.post("")
def create_group(db: Session = Depends(get_db),
                 user: User = require(permissions.can_create_group, creation_workspace),
                 workspace_id: int = Depends(creation_workspace),
                 name: str = Form(""), description: str = Form("")):
    try:
        group = groups.create_group(db, user, name, description, workspace_id)
    except GroupError as exc:
        db.rollback()
        raise HTTPException(exc.status_code, str(exc)) from exc
    response = _result(id=group.id)
    response.headers["Location"] = f"/groups/{group.id}"  # the audit log takes the new group from it
    return response


@router.get("/{group_id}")
def group_detail(request: Request, db: Session = Depends(get_db),
                 group: TrainingGroup = group_for(permissions.can_view_group), days: str = ""):
    return group_data(request, db, group, groups.parse_days(days))


@router.get("/{group_id}/review")
def group_review(request: Request, db: Session = Depends(get_db),
                 group: TrainingGroup = group_for(permissions.can_view_group)):
    coach_id = request.state.user.id
    clips, pager = groups.review_queue(db, group, coach_id, parse_page(request.query_params.get("page")))
    return JSONResponse({
        "group": _summary(group), "page": pager.page, "pages": pager.pages,
        "items": [{"id": clip.id, "match": clip.match.title, "time": format_clock(clip.time_sec),
                   "category": clip.category_label, "official": clip.official_label,
                   "description": clip.description} for clip in clips],
    }, headers={"Cache-Control": "no-store"})


@router.post("/{group_id}/edit")
def update_group(db: Session = Depends(get_db),
                 group: TrainingGroup = group_for(permissions.can_manage_group),
                 name: str = Form(""), description: str = Form("")):
    try:
        groups.update_group(db, group, name, description)
    except GroupError as exc:
        db.rollback()
        raise HTTPException(exc.status_code, str(exc)) from exc
    return _result(id=group.id)


def _add(request: Request, db: Session, group: TrainingGroup, role: str, user_id: str):
    try:
        groups.add_member(db, group, user_id, role, request.state.user)
    except GroupError as exc:
        db.rollback()
        raise HTTPException(exc.status_code, str(exc)) from exc
    return _result()


@router.post("/{group_id}/referees")
def add_referee(request: Request, db: Session = Depends(get_db),
                group: TrainingGroup = group_for(permissions.can_manage_group),
                user_id: str = Form("")):
    return _add(request, db, group, "referee", user_id)


@router.post("/{group_id}/coaches")
def add_coach(request: Request, db: Session = Depends(get_db),
              group: TrainingGroup = group_for(permissions.can_manage_group),
              user_id: str = Form("")):
    return _add(request, db, group, "coach", user_id)


@router.post("/{group_id}/referees/{user_id}/remove")
def remove_referee(user_id: int, db: Session = Depends(get_db),
                   group: TrainingGroup = group_for(permissions.can_manage_group)):
    try:
        groups.remove_referee(db, group, user_id)
    except GroupError as exc:
        db.rollback()
        raise HTTPException(exc.status_code, str(exc)) from exc
    return _result()


@router.post("/{group_id}/coaches/{user_id}/remove")
def remove_coach(request: Request, user_id: int, db: Session = Depends(get_db),
                 group: TrainingGroup = group_for(permissions.can_manage_group)):
    try:
        groups.remove_coach(db, group, user_id)
    except GroupError as exc:
        db.rollback()
        raise HTTPException(exc.status_code, str(exc)) from exc
    if not permissions.can_manage_group(request.state.user, group):  # a coach who removed themself
        return _result(left=True)
    return _result()


@router.post("/{group_id}/delete")
def delete_group(db: Session = Depends(get_db), group: TrainingGroup = group_for(permissions.can_manage_group)):
    groups.delete_group(db, group)
    return _result()
