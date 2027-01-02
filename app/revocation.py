"""Takes back the links an account handed out, once it loses the right behind them. Nothing here commits, so the
revocation is part of the change that causes it.
"""
from __future__ import annotations

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app import archive, permissions, workspaces
from app.models import Clip, ShareLink, ShareLinkClip, User, Video, WorkspaceInvite, WorkspaceRegistration
from app.timeutil import utcnow


def public_links(db: Session, creator: User, workspace_id: int) -> None:
    """The account's public links to content of the workspace; its links elsewhere stay."""
    matches = workspaces.home_match_ids(workspace_id)
    of_recording = ShareLink.video_id.in_(select(Video.id).where(Video.match_id.in_(matches)))
    of_clips = ShareLink.id.in_(select(ShareLinkClip.link_id).join(Clip, Clip.id == ShareLinkClip.clip_id)
                                .where(Clip.match_id.in_(matches)))
    for link in db.scalars(select(ShareLink).where(
            ShareLink.created_by == creator.id, ShareLink.revoked_at.is_(None), of_recording | of_clips)):
        link.revoked_at = utcnow()


def invite_links(db: Session, creator: User) -> None:
    """The invite links the account may no longer manage (all of them for a deactivated one). Call after the change
    that took the right away.
    """
    now = utcnow()
    db.flush()
    lost = [invite for invite in db.scalars(select(WorkspaceInvite).where(
        WorkspaceInvite.created_by == creator.id, WorkspaceInvite.revoked_at.is_(None),
        WorkspaceInvite.expires_at > now))
        if not permissions.can_view_members(creator, invite.workspace)]
    if not lost:
        return
    with archive.writes_allowed(db):  # taking access away stays possible in an archived workspace
        for invite in lost:
            invite.revoked_at = now
        db.execute(delete(WorkspaceRegistration).where(
            WorkspaceRegistration.invite_id.in_([invite.id for invite in lost])))
        db.flush()
