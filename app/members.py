"""Changes to workspaces and their memberships. Who may make them is decided in `app/permissions.py`; this module
keeps the data consistent. Content always stays in its workspace, only the account's ties to it are cut.
"""
from __future__ import annotations

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import notify, revocation, uploads, workspaces
from app.models import (AuthSession, Clip, GroupMember, Match, TrainingGroup, UploadSession, User, Video,
                        Workspace)
from app.timeutil import utcnow

NAME_MAX = 100
TAKEN_MESSAGE = "Organizacja o tej nazwie już istnieje."


class MemberError(ValueError):
    pass


def create_workspace(db: Session, name: str) -> Workspace:
    name = " ".join(name.split())
    if not name:
        raise MemberError("Podaj nazwę organizacji.")
    if len(name) > NAME_MAX:
        raise MemberError(f"Nazwa organizacji: najwyżej {NAME_MAX} znaków.")
    # In Python, because SQLite folds the case of ASCII letters only.
    if name.casefold() in {other.casefold() for other in db.scalars(select(Workspace.name))}:
        raise MemberError(TAKEN_MESSAGE)
    workspace = Workspace(name=name)
    db.add(workspace)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise MemberError(TAKEN_MESSAGE) from None
    return workspace


def archive(db: Session, workspace: Workspace) -> None:
    """The workspace becomes read-only (app/archive.py). Nobody keeps it selected, so that whoever has a live one
    lands there.
    """
    if workspace.archived_at is not None:
        raise MemberError("Organizacja jest już zarchiwizowana.")
    workspace.archived_at = utcnow()
    db.execute(update(AuthSession).where(AuthSession.workspace_id == workspace.id).values(workspace_id=None))
    db.commit()


def restore(db: Session, workspace: Workspace) -> None:
    """The clocks of retention and of unfinished uploads stood still, so nothing is due because of the archive."""
    if workspace.archived_at is None:
        raise MemberError("Organizacja nie jest zarchiwizowana.")
    now = utcnow()
    paused = now - workspace.archived_at
    workspace.archived_at = None
    db.flush()  # first: what follows would be refused otherwise
    for video in db.scalars(select(Video).join(Match, Match.id == Video.match_id).where(
            Match.workspace_id == workspace.id, Video.purged_at.is_(None), Video.expires_at.is_not(None))):
        video.expires_at += paused
    for upload in db.scalars(select(UploadSession).where(
            UploadSession.offset_bytes < UploadSession.size_bytes,
            workspaces.belongs(UploadSession, [workspace.id]))):
        upload.updated_at = min(now, upload.updated_at + paused)
    db.commit()


def pending_work(db: Session, workspace: Workspace) -> dict[str, int]:
    """What would wait for a restore if the workspace were archived now."""
    matches = workspaces.home_match_ids(workspace.id)
    videos = db.scalar(select(func.count()).select_from(Video).where(
        Video.match_id.in_(matches), Video.status.in_(("queued", "processing"))))
    clips = db.scalar(select(func.count()).select_from(Clip).where(
        Clip.match_id.in_(matches), Clip.status == "queued"))
    uploading = db.scalar(select(func.count()).select_from(UploadSession).where(
        UploadSession.offset_bytes < UploadSession.size_bytes,
        workspaces.belongs(UploadSession, [workspace.id])))
    return {"videos": videos, "clips": clips, "uploads": uploading}


def active_member(db: Session, workspace: Workspace, user_id: int) -> User | None:
    return db.get(User, user_id) if workspaces.is_listed(db, user_id, workspace.id) else None


def members(db: Session, workspace: Workspace) -> list[User]:
    return list(db.scalars(select(User).where(User.id.in_(workspaces.member_ids(workspace.id)))
                           .order_by(User.is_active.desc(), User.name, User.id)))


def _account(db: Session, user_id: str) -> User:
    user = db.get(User, int(user_id)) if user_id.isdigit() else None
    if user is None or not user.is_active:
        raise MemberError("Wybierz aktywne konto z listy.")
    return user


def _enrol(user: User, workspace_id: int, roles) -> None:
    """A pending request becomes a membership only by approval (app/invites.py)."""
    member = user.membership(workspace_id)
    if member is None:
        user.set_member_roles(workspace_id, roles)
    elif member.status != "active":
        raise MemberError(f"{user.name} czeka na zatwierdzenie — najpierw zatwierdź albo odrzuć prośbę.")


def add(db: Session, workspace: Workspace, user_id: str) -> User:
    """An added account starts as a referee."""
    user = _account(db, user_id)
    if workspaces.is_listed(db, user.id, workspace.id):
        raise MemberError(f"{user.name} już należy do tej organizacji.")
    _enrol(user, workspace.id, {"referee"})
    db.commit()
    return user


def set_coordinator(db: Session, workspace: Workspace, user_id: str) -> User:
    """The previous coordinator stays a member with the roles they were given explicitly."""
    user = _account(db, user_id)
    _enrol(user, workspace.id, ())
    previous = db.get(User, workspace.coordinator_id) if workspace.coordinator_id else None
    workspace.coordinator_id = user.id
    if previous is not None:
        db.flush()
        db.expire(previous, ["coordinated"])
        revocation.invite_links(db, previous)
    db.commit()
    return user


def set_role(db: Session, workspace: Workspace, user: User, role: str, held: bool) -> None:
    roles = user.membership(workspace.id).roles
    user.set_member_roles(workspace.id, roles | {role} if held else roles - {role})
    revocation.invite_links(db, user)
    db.commit()


def _leave_groups(db: Session, workspace: Workspace, user: User, actor: User) -> list[str]:
    """Takes the account out of the workspace's training groups. A group left without a coach could be opened by
    administrators only, so the coordinator takes it over; returns the names of those groups.
    """
    rows = db.scalars(select(GroupMember).join(TrainingGroup, TrainingGroup.id == GroupMember.group_id).where(
        TrainingGroup.workspace_id == workspace.id, GroupMember.user_id == user.id)
        .order_by(TrainingGroup.name)).all()
    heir = workspace.coordinator_id if workspace.coordinator_id != user.id else None
    handed_over = []
    for row in rows:
        group, led = row.group, row.role == "coach"
        group.members.remove(row)
        if not led or group.coaches or heir is None or workspace.archived_at is not None:
            continue
        existing = next((m for m in group.members if m.user_id == heir), None)
        if existing is None:
            group.members.append(GroupMember(user_id=heir, role="coach"))
            db.flush()
            notify.group_added(db, group, heir, actor.id)
        else:
            existing.role = "coach"
        handed_over.append(group.name)
    return handed_over


def remove(db: Session, workspace: Workspace, user: User, actor: User) -> list[str]:
    """Returns the names of the training groups the coordinator took over. Crew slots, clips, sheets and the rest
    of the account's content stay as they are. In an archived workspace nothing is handed over or deleted: the
    account only loses its place and its links.
    """
    handed_over = _leave_groups(db, workspace, user, actor)
    if workspace.coordinator_id == user.id:
        workspace.coordinator_id = None
    user.member_rows.remove(user.membership(workspace.id))
    db.execute(update(AuthSession).where(AuthSession.user_id == user.id, AuthSession.workspace_id == workspace.id)
               .values(workspace_id=None))
    revocation.public_links(db, user, workspace.id)
    revocation.invite_links(db, user)
    db.commit()
    if not user.is_admin and workspace.archived_at is None:  # an administrator can still finish the upload
        # Nobody else can finish it, and it would hold disk space until it expires.
        for upload in db.scalars(select(UploadSession).where(
                UploadSession.user_id == user.id, UploadSession.offset_bytes < UploadSession.size_bytes,
                workspaces.belongs(UploadSession, [workspace.id]))).all():
            uploads.discard(db, upload)
    return handed_over
