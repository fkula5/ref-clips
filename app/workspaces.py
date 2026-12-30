"""Object-level access by workspace. An object belongs to one workspace; only its active members and global
administrators reach it. Everybody else must be answered exactly as if it did not exist, so callers turn a
refusal into the same response they give for an unknown id.

Collections are narrower than access: they show one workspace (the current one of the request), for administrators
too. The filters below take that id; None (an account without a membership) matches nothing.
"""
from __future__ import annotations

from sqlalchemy import exists, false, func, or_, select
from sqlalchemy.orm import Session

from app import permissions
from app.models import (DEFAULT_WORKSPACE_ID, AuthSession, Clip, Comment, Match, MatchScoresheet, Notification,
                        PeriodMark, Rating, SelfAssessment, ShareLink, Sheet, TrainingGroup, TrainingSet,
                        UploadSession, User, UserRole, Video, Workspace, WorkspaceMember, WorkspaceMemberRole)

NO_WORKSPACE_MESSAGE = "Nie należysz do żadnej organizacji, więc nie możesz dodawać treści."


def memberships(user_id: int):
    """Subquery: the workspaces the account is an active member of."""
    return select(WorkspaceMember.workspace_id).where(
        WorkspaceMember.user_id == user_id, WorkspaceMember.status == "active")


def managed_by(user_id: int):
    """Subquery: the workspaces whose join requests the account handles; all of them for an administrator."""
    admin = exists(select(UserRole.user_id).where(UserRole.user_id == user_id, UserRole.role == permissions.ADMIN))
    coach = exists(select(WorkspaceMemberRole.role).where(
        WorkspaceMemberRole.workspace_id == Workspace.id, WorkspaceMemberRole.user_id == user_id,
        WorkspaceMemberRole.role == permissions.COACH))
    return select(Workspace.id).where(
        or_(admin, Workspace.id.in_(memberships(user_id)) & or_(coach, Workspace.coordinator_id == user_id)))


def pending_names(db: Session, user_id: int) -> list[str]:
    """All a pending member learns about a workspace, including that its request cannot be approved for now."""
    rows = db.execute(select(Workspace.name, Workspace.archived_at)
                      .join(WorkspaceMember, WorkspaceMember.workspace_id == Workspace.id)
                      .where(WorkspaceMember.user_id == user_id, WorkspaceMember.status == "pending")
                      .order_by(Workspace.name))
    return [f"{name} (zarchiwizowana)" if archived_at else name for name, archived_at in rows]


def member_ids(workspace_id: int | None):
    """Subquery: the accounts that are active members, i.e. who may be offered and chosen there. An administrator
    is one only with a membership of their own.
    """
    return select(WorkspaceMember.user_id).where(
        WorkspaceMember.workspace_id == workspace_id, WorkspaceMember.status == "active")


def role_holder_ids(workspace_id: int | None, role: str):
    """Subquery: the active members who hold the role there; the SQL twin of `User.roles_in`."""
    holds = exists(select(WorkspaceMemberRole.role).where(
        WorkspaceMemberRole.workspace_id == WorkspaceMember.workspace_id,
        WorkspaceMemberRole.user_id == WorkspaceMember.user_id, WorkspaceMemberRole.role == role))
    if role == permissions.COACH:
        holds = or_(holds, exists(select(Workspace.id).where(
            Workspace.id == WorkspaceMember.workspace_id, Workspace.coordinator_id == WorkspaceMember.user_id)))
    return member_ids(workspace_id).where(holds)


def is_listed(db: Session, user_id: int, workspace_id: int | None) -> bool:
    return db.scalar(member_ids(workspace_id).where(WorkspaceMember.user_id == user_id)) is not None


def match_ids(workspace_id: int | None):
    return select(Match.id).where(Match.workspace_id == workspace_id)


def belongs(model: type[SelfAssessment] | type[UploadSession], workspace_ids):
    """SQL twin of `workspaces_of` for the rows that have their own column only while there is no match.
    `workspace_ids` is a list or a subquery.
    """
    return or_(model.match_id.is_(None) & model.workspace_id.in_(workspace_ids),
               model.match_id.in_(select(Match.id).where(Match.workspace_id.in_(workspace_ids))))


def outside(model: type[SelfAssessment] | type[UploadSession], workspace_ids):
    """The negation of `belongs`; `match_id` is NULL for some rows, hence the coalesce."""
    return ~func.coalesce(belongs(model, workspace_ids), false())


def default_live(db: Session) -> int | None:
    """The first workspace that is not archived."""
    return db.scalar(select(Workspace.id).where(Workspace.archived_at.is_(None)).order_by(Workspace.id).limit(1))


def current(db: Session, user: User, session: AuthSession) -> int | None:
    """The workspace whose content the lists show and new content without a parent goes to. An archived one is
    selected by default only when the account has no other.
    """
    if session.workspace_id is not None and is_member(db, user, session.workspace_id):
        return session.workspace_id
    first = db.execute(select(Workspace.id, Workspace.archived_at).where(Workspace.id.in_(memberships(user.id)))
                       .order_by(Workspace.archived_at.is_not(None), Workspace.id).limit(1)).first()
    if first is not None and first.archived_at is None:
        return first.id
    if user.is_admin:
        return default_live(db) or (first.id if first else DEFAULT_WORKSPACE_ID)
    return first.id if first else None


def available(db: Session, user: User) -> list[Workspace]:
    """The workspaces the account can switch to: its memberships, every workspace for an administrator."""
    query = select(Workspace).order_by(Workspace.name, Workspace.id)
    if not user.is_admin:
        query = query.where(Workspace.id.in_(memberships(user.id)))
    return list(db.scalars(query))


def is_member(db: Session, user: User, workspace_id: int) -> bool:
    if user.is_admin:
        return True
    membership = db.get(WorkspaceMember, (workspace_id, user.id))
    return membership is not None and membership.status == "active"


def workspaces_of(db: Session, obj) -> set[int]:
    match obj:
        case Match() | TrainingSet() | TrainingGroup():
            return {obj.workspace_id}
        case Video() | Clip() | Sheet() | MatchScoresheet():
            return {obj.match.workspace_id}
        case PeriodMark():
            return workspaces_of(db, obj.video)
        case Rating():
            return workspaces_of(db, obj.clip)
        case Comment():
            return workspaces_of(db, obj.clip or obj.match)
        # Their own column only counts while there is no match.
        case SelfAssessment():
            return {obj.match.workspace_id if obj.match else obj.workspace_id}
        case UploadSession():
            parent = db.get(Match, obj.match_id) if obj.match_id else None
            return {parent.workspace_id if parent else obj.workspace_id}
        case ShareLink():
            if obj.video is not None:
                return workspaces_of(db, obj.video)
            return {item.clip.match.workspace_id for item in obj.items}
        case Notification():
            if obj.workspace_id is not None:
                return {obj.workspace_id}
            target = obj.group or obj.self_assessment or obj.match or obj.clip or obj.sheet
            return workspaces_of(db, target) if target else set()
    raise TypeError(f"No workspace rule for {type(obj).__name__}")


def workspace_of(db: Session, obj) -> int:
    """The single workspace of anything but a share link or a notification."""
    (workspace_id,) = workspaces_of(db, obj)
    return workspace_id


def can_access(db: Session, user: User, obj) -> bool:
    if user.is_admin:
        return True
    found = workspaces_of(db, obj)
    if not found:  # a share link whose clips are all gone: only its creator still has business with it
        return isinstance(obj, ShareLink) and obj.created_by == user.id
    return all(is_member(db, user, workspace_id) for workspace_id in found)


def get(db: Session, user: User, model: type, ident):
    """`db.get` for an id taken from a request: None for a missing and for a foreign object alike."""
    obj = db.get(model, ident)
    return obj if obj is not None and can_access(db, user, obj) else None
