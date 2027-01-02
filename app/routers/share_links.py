from __future__ import annotations

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy.orm import Session

from app import permissions, share
from app.auth import require
from app.db import get_db
from app.loaders import current_workspace, get_share_link, get_video
from app.models import ShareLink, User, Video

router = APIRouter(prefix="/share-links")


@router.post("")
def create_link(request: Request, db: Session = Depends(get_db), user: User = require(permissions.can_view),
                clip_ids: list[str] = Form(default=[]), days: str = Form(""),
                context: int | None = Depends(current_workspace)):
    """A failure on any clip rejects the whole form (no partial link)."""
    try:
        _, code = share.create_link(db, user, clip_ids, days, context)
    except share.ShareError as exc:
        db.rollback()
        raise HTTPException(exc.status_code, str(exc)) from None
    return JSONResponse({"url": share.public_url(request, code)}, status_code=201,
                        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})


@router.post("/videos/{video_id}")
def create_video_link(request: Request, db: Session = Depends(get_db), video: Video = Depends(get_video),
                      user: User = require(permissions.can_share_video, get_video), days: str = Form("")):
    try:
        _, code = share.create_video_link(db, user, video, days)
    except share.ShareError as exc:
        db.rollback()
        raise HTTPException(exc.status_code, str(exc)) from None
    return JSONResponse({"url": share.public_url(request, code)}, status_code=201,
                        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})


@router.post("/{link_id}/revoke")
def revoke_link(db: Session = Depends(get_db), link: ShareLink = Depends(get_share_link),
                user: User = require(permissions.can_revoke_share, get_share_link)):
    share.revoke(db, link)
    return Response(status_code=204)
