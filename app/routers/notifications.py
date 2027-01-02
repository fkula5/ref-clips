"""A notification of someone else is answered with 404, never 403. Opening one is a POST (it changes state) that
answers with the target, so a plain GET link or a prefetch never marks anything as read.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import notify, permissions, services, sharing, workspaces
from app.auth import current_user, require
from app.db import get_db
from app.models import NOTIFICATION_KINDS, RATING_VERDICTS, Notification, User
from app.pagination import parse_page
from app.timeutil import local

router = APIRouter()


def own_notification(notification_id: int, db: Session = Depends(get_db),
                     user: User = Depends(current_user)) -> Notification:
    notification = db.scalar(select(Notification).where(Notification.id == notification_id,
                                                        notify.addressed_to(user.id)))
    if notification is None or not permissions.can_view_notification(user, notification):
        raise HTTPException(404, "Nie ma takiego powiadomienia")
    return notification


@router.get("/notifications")
def notification_list(request: Request, db: Session = Depends(get_db), user: User = require(permissions.can_view)):
    items, pager = notify.page_of(db, user.id, parse_page(request.query_params.get("page")))
    return JSONResponse({
        "items": [{
            "id": item.id, "unread": item.is_unread, "date": local(item.created_at),
            "actor": item.actor.name if item.actor else "Ktoś",
            "kind": NOTIFICATION_KINDS[item.kind],
            "context": (item.workspace.name if item.workspace else item.group.name if item.group else "klip bez meczu" if item.clip and item.clip.match.standalone
                        else item.match.teams if item.match else
                        item.self_assessment.teams if item.self_assessment else ""),
            "moment": (services.period_short(item.clip.video.marks, item.clip.time_sec)
                       if item.clip and not item.group and not item.clip.match.standalone else ""),
            "verdict": RATING_VERDICTS.get(item.verdict, ""),
        } for item in items],
        "page": pager.page, "pages": pager.pages, "unread": notify.unread_count(db, user.id),
    }, headers={"Cache-Control": "no-store"})


@router.get("/notifications/bell")
def bell(db: Session = Depends(get_db), user: User = require(permissions.can_view)):
    return JSONResponse({"unread": notify.unread_count(db, user.id)}, headers={"Cache-Control": "no-store"})


@router.post("/notifications/read-all")
def read_all(db: Session = Depends(get_db), user: User = require(permissions.can_view)):
    notify.mark_all_read(db, user.id)
    db.commit()
    return Response(status_code=204)


@router.post("/notifications/{notification_id}/read")
def read_one(db: Session = Depends(get_db), notification: Notification = Depends(own_notification)):
    notify.mark_read(notification)
    db.commit()
    return Response(status_code=204)


@router.post("/notifications/{notification_id}/open")
def open_target(request: Request, db: Session = Depends(get_db),
                notification: Notification = Depends(own_notification)):
    """With shared matches a target shows in several workspaces, so the one of the event is selected."""
    answer = {"target": notify.target_url(notification)}
    if sharing.enabled() and workspaces.is_member(db, request.state.user, notification.context_workspace_id):
        request.state.session.workspace_id = answer["workspace_id"] = notification.context_workspace_id
    notify.mark_read(notification)
    notify.mark_target_read(db, notification.recipient_id, context=notification.context_workspace_id,
                            **notify.target_of(notification))
    db.commit()
    return JSONResponse(answer, headers={"Cache-Control": "no-store"})
