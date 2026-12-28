"""Object-level access by workspace. An object belongs to one workspace; only its active members and global
administrators reach it. Everybody else must be answered exactly as if it did not exist, so callers turn a
refusal into the same response they give for an unknown id.
"""
from __future__ import annotations

from sqlalchemy.orm import Session

from app import permissions
from app.models import (Clip, Comment, Match, MatchScoresheet, Notification, PeriodMark, Rating, SelfAssessment,
                        ShareLink, Sheet, TrainingGroup, TrainingSet, UploadSession, User, Video, WorkspaceMember)


def is_member(db: Session, user: User, workspace_id: int) -> bool:
    if permissions.ADMIN in user.roles:
        return True
    membership = db.get(WorkspaceMember, (workspace_id, user.id))
    return membership is not None and membership.status == "active"


def _workspaces_of(db: Session, obj) -> set[int]:
    match obj:
        case Match() | TrainingSet() | TrainingGroup():
            return {obj.workspace_id}
        case Video() | Clip() | Sheet() | MatchScoresheet():
            return {obj.match.workspace_id}
        case PeriodMark():
            return _workspaces_of(db, obj.video)
        case Rating():
            return _workspaces_of(db, obj.clip)
        case Comment():
            return _workspaces_of(db, obj.clip or obj.match)
        # Their own column only counts while there is no match.
        case SelfAssessment():
            return {obj.match.workspace_id if obj.match else obj.workspace_id}
        case UploadSession():
            parent = db.get(Match, obj.match_id) if obj.match_id else None
            return {parent.workspace_id if parent else obj.workspace_id}
        case ShareLink():
            if obj.video is not None:
                return _workspaces_of(db, obj.video)
            return {item.clip.match.workspace_id for item in obj.items}
        case Notification():
            target = obj.group or obj.self_assessment or obj.match or obj.clip or obj.sheet
            return _workspaces_of(db, target) if target else set()
    raise TypeError(f"No workspace rule for {type(obj).__name__}")


def can_access(db: Session, user: User, obj) -> bool:
    if permissions.ADMIN in user.roles:
        return True
    found = _workspaces_of(db, obj)
    if not found:  # a share link whose clips are all gone: only its creator still has business with it
        return isinstance(obj, ShareLink) and obj.created_by == user.id
    return all(is_member(db, user, workspace_id) for workspace_id in found)


def get(db: Session, user: User, model: type, ident):
    """`db.get` for an id taken from a request: None for a missing and for a foreign object alike."""
    obj = db.get(model, ident)
    return obj if obj is not None and can_access(db, user, obj) else None
