"""Every write route goes through CSRF (router included with `PROTECTED`) and `auth.require(...)`."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from fastapi import APIRouter, Depends, Form, HTTPException
from fastapi.responses import JSONResponse, Response
from sqlalchemy.orm import Session

from app import archive, feedback, permissions, workspaces
from app.auth import require
from app.db import get_db
from app.feedback import FeedbackError
from app.loaders import get_clip, get_match, row_workspace, writing_to_clip, writing_to_match
from app.models import Clip, Comment, Match, Rating, User
from app.timeutil import local

router = APIRouter()


def get_clip_rating(rating_id: int, clip: Clip = Depends(get_clip), db: Session = Depends(get_db),
                    context: int | None = Depends(row_workspace)) -> Rating:
    rating = db.get(Rating, rating_id)
    if rating is None or rating.clip_id != clip.id or not workspaces.shows(rating, context):
        raise HTTPException(404, "Nie ma takiej oceny")
    return rating


def _save_rating(db: Session, action: Callable[[], object]):
    try:
        action()
    except FeedbackError as exc:
        db.rollback()
        raise HTTPException(exc.status_code, str(exc)) from exc
    db.commit()
    return Response(status_code=204)


@router.post("/clips/{clip_id}/rating")
def save_rating(db: Session = Depends(get_db), clip: Clip = Depends(get_clip),
                user: User = require(permissions.can_rate, writing_to_clip),
                workspace_id: int = Depends(writing_to_clip),
                verdict: str = Form(""), comment: str = Form("")):
    return _save_rating(db, lambda: feedback.save_own_rating(db, clip, user.id, verdict, comment,
                                                             workspace_id=workspace_id))


@router.post("/clips/{clip_id}/ratings/{rating_id}/edit")
def edit_rating(db: Session = Depends(get_db), clip: Clip = Depends(get_clip),
                rating: Rating = Depends(get_clip_rating),
                user: User = require(permissions.can_edit_rating, get_clip_rating),
                verdict: str = Form(""), comment: str = Form("")):
    return _save_rating(db, lambda: feedback.edit_rating(db, rating, verdict, comment, user.id))


@router.post("/clips/{clip_id}/ratings/{rating_id}/delete")
def delete_rating(db: Session = Depends(get_db), clip: Clip = Depends(get_clip),
                  rating: Rating = Depends(get_clip_rating),
                  user: User = require(permissions.can_delete_rating, get_clip_rating)):
    db.delete(rating)
    db.commit()
    return Response(status_code=204)


@dataclass(frozen=True)
class CommentScope:
    prefix: str
    id_name: str
    column: str
    loader: Callable
    writing: Callable

    def base(self, parent: Clip | Match) -> str:
        return f"{self.prefix}/{parent.id}"


CLIP_SCOPE = CommentScope("/clips", "clip_id", "clip_id", get_clip, writing_to_clip)
MATCH_SCOPE = CommentScope("/matches", "match_id", "match_id", get_match, writing_to_match)


def register_comment_routes(scope: CommentScope) -> None:
    prefix, id_name = scope.prefix, scope.id_name

    def get_scoped_comment(comment_id: int, parent=Depends(scope.loader), db: Session = Depends(get_db),
                           context: int | None = Depends(row_workspace)) -> Comment:
        comment = db.get(Comment, comment_id)
        if comment is None or getattr(comment, scope.column) != parent.id or not workspaces.shows(comment, context):
            raise HTTPException(404, "Nie ma takiego komentarza")
        return comment

    @router.get(f"{prefix}/{{{id_name}}}/comments")
    def older_comments(db: Session = Depends(get_db), parent=Depends(scope.loader),
                       user: User = require(permissions.can_view), before: int | None = None,
                       context: int | None = Depends(row_workspace)):
        match = parent if isinstance(parent, Match) else parent.match
        viewing = workspaces.viewing(match, context)
        comments, older_before = feedback.comments_of(
            db, workspace_id=viewing, before=before, **{scope.column: parent.id})
        writable = viewing is not None and not archive.is_archived(db, viewing)
        return JSONResponse({
            "items": [{"id": comment.id, "author": comment.author.name, "date": local(comment.created_at),
                       "text": comment.body,
                       "can_edit": writable and permissions.can_edit_comment(user, comment),
                       "can_delete": writable and permissions.can_delete_comment(user, comment)}
                      for comment in comments],
            "older_before": older_before,
        }, headers={"Cache-Control": "no-store"})

    @router.post(f"{prefix}/{{{id_name}}}/comments")
    def add_comment(db: Session = Depends(get_db), parent=Depends(scope.loader),
                    user: User = require(permissions.can_comment), workspace_id: int = Depends(scope.writing),
                    body: str = Form("")):
        try:
            feedback.create_comment(db, user.id, body, workspace_id=workspace_id, **{scope.column: parent.id})
        except FeedbackError as exc:
            db.rollback()
            raise HTTPException(exc.status_code, str(exc)) from exc
        db.commit()
        return Response(status_code=204)

    @router.post(f"{prefix}/{{{id_name}}}/comments/{{comment_id}}/edit")
    def edit_comment(db: Session = Depends(get_db), comment: Comment = Depends(get_scoped_comment),
                     user: User = require(permissions.can_edit_comment, get_scoped_comment),
                     body: str = Form("")):
        try:
            feedback.edit_comment(comment, body)
        except FeedbackError as exc:
            db.rollback()
            raise HTTPException(exc.status_code, str(exc)) from exc
        db.commit()
        return Response(status_code=204)

    @router.post(f"{prefix}/{{{id_name}}}/comments/{{comment_id}}/delete")
    def delete_comment(db: Session = Depends(get_db), comment: Comment = Depends(get_scoped_comment),
                       user: User = require(permissions.can_delete_comment, get_scoped_comment)):
        db.delete(comment)
        db.commit()
        return Response(status_code=204)


register_comment_routes(CLIP_SCOPE)
register_comment_routes(MATCH_SCOPE)
