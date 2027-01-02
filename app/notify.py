"""In-app notifications. The creating functions never commit: they run in the transaction of the event, so a
notification exists exactly when the event does. Nobody is notified about their own action, and only
active members of the workspace it happened in who may see the target get one (a set, so a person who is both crew
and author gets one). A member who leaves stops seeing that workspace's notifications.
"""
from __future__ import annotations

from collections.abc import Callable, Iterable
from datetime import timedelta

from sqlalchemy import and_, delete, func, or_, select, update
from sqlalchemy.orm import Session, selectinload

from app import config, permissions, sharing, workspaces
from app.models import (Clip, Comment, GroupMember, Match, Notification, Rating, SelfAssessment, Sheet, TrainingGroup,
                        User, UserRole, Video, Workspace)
from app.pagination import Page, paginate
from app.timeutil import utcnow


def _crew(match: Match) -> set[int]:
    return {o.user_id for o in match.officials if o.user_id is not None}


def _commenters(db: Session, scope, workspace_id: int) -> set[int]:
    return set(db.scalars(select(Comment.author_id).where(scope, Comment.workspace_id == workspace_id).distinct()))


def _deliver(db: Session, recipients: Iterable[int | None], *, workspace_id: int, actor_id: int, kind: str,
             match: Match | None,
             clip: Clip | None = None, sheet: Sheet | None = None, group: TrainingGroup | None = None,
             self_assessment: SelfAssessment | None = None,
             verdict: str | None = None,
             may_see: Callable[[User], bool] = permissions.can_view) -> None:
    wanted = {r for r in recipients if r is not None} - {actor_id}
    if not wanted:
        return
    now = utcnow()
    for user in db.scalars(select(User).where(User.id.in_(wanted), User.id.in_(workspaces.member_ids(workspace_id)))
                           .order_by(User.id)):
        if may_see(user):
            db.add(Notification(
                recipient_id=user.id, kind=kind, actor_id=actor_id, match_id=match.id if match else None,
                clip_id=clip.id if clip else None, sheet_id=sheet.id if sheet else None,
                self_assessment_id=self_assessment.id if self_assessment else None,
                group_id=group.id if group else None, verdict=verdict, context_workspace_id=workspace_id,
                created_at=now))
    db.flush()


def rating_saved(db: Session, rating: Rating, actor_id: int, *, changed: bool) -> None:
    clip, here = rating.clip, rating.workspace_id
    _deliver(db, [*_crew(clip.match), clip.author_id, *_commenters(db, Comment.clip_id == clip.id, here)],
             workspace_id=here, actor_id=actor_id, kind="rating_changed" if changed else "rating", match=clip.match,
             clip=clip, verdict=rating.verdict)


def comment_added(db: Session, comment: Comment) -> None:
    here = comment.workspace_id
    if comment.clip_id is not None:
        clip = comment.clip
        _deliver(db, [*_crew(clip.match), clip.author_id, *_commenters(db, Comment.clip_id == clip.id, here)],
                 workspace_id=here, actor_id=comment.author_id, kind="clip_comment", match=clip.match, clip=clip)
    else:
        match = comment.match
        _deliver(db, [*_crew(match), match.created_by, *_commenters(db, Comment.match_id == match.id, here)],
                 workspace_id=here, actor_id=comment.author_id, kind="match_comment", match=match)


def sheet_published(db: Session, sheet: Sheet) -> None:
    _deliver(db, _crew(sheet.match), workspace_id=sheet.workspace_id, actor_id=sheet.coach_id, kind="sheet_published",
             match=sheet.match, sheet=sheet, may_see=lambda user: permissions.can_view_sheet(user, sheet))


def self_assessment_submitted(db: Session, sa: SelfAssessment) -> None:
    """The coaches of the groups the author belongs to as a referee; the sheet itself is open to every coach
    and admin on the list page.
    """
    groups = (select(GroupMember.group_id).join(TrainingGroup, TrainingGroup.id == GroupMember.group_id)
              .where(GroupMember.user_id == sa.user_id, GroupMember.role == "referee",
                     TrainingGroup.workspace_id == sa.workspace_id))
    coaches = db.scalars(select(GroupMember.user_id).where(GroupMember.group_id.in_(groups),
                                                           GroupMember.role == "coach"))
    _deliver(db, coaches, workspace_id=sa.workspace_id, actor_id=sa.user_id, kind="self_assessment", match=sa.match,
             self_assessment=sa, may_see=lambda user: permissions.can_view_self_assessment(user, sa))


def group_added(db: Session, group: TrainingGroup, user_id: int, actor_id: int) -> None:
    _deliver(db, [user_id], workspace_id=group.workspace_id, actor_id=actor_id, kind="group_added", match=None,
             group=group)


def join_requested(db: Session, workspace: Workspace, user: User) -> None:
    """Tells everybody who can decide: the coordinator, the coaches and the administrators."""
    admins = select(UserRole.user_id).where(UserRole.role == permissions.ADMIN)
    now = utcnow()
    for recipient_id in db.scalars(select(User.id).where(
            User.is_active.is_(True), User.id != user.id,
            or_(User.id.in_(workspaces.role_holder_ids(workspace.id, permissions.COACH)), User.id.in_(admins)))
            .order_by(User.id)):
        db.add(Notification(recipient_id=recipient_id, kind="join_request", actor_id=user.id,
                            workspace_id=workspace.id, context_workspace_id=workspace.id, created_at=now))
    db.flush()


def join_request_closed(db: Session, workspace_id: int, user_id: int) -> None:
    db.execute(delete(Notification).where(Notification.kind == "join_request",
                                          Notification.workspace_id == workspace_id, Notification.actor_id == user_id))


def _made_there(column, model):
    """The notification has no such target, or the target is still in the workspace the event happened in: a row
    of that workspace, or a match that shows there.
    """
    there = (sharing.shown_in(Notification.context_workspace_id) if model is Match
             else model.workspace_id == Notification.context_workspace_id)
    return or_(column.is_(None), select(model.id).where(model.id == column, there).correlate(Notification).exists())


def addressed_to(user_id: int):
    """The account's notifications about what happened in workspaces it still belongs to (all of them, not only the
    current one), and the join requests it can still decide.
    """
    return (Notification.recipient_id == user_id) & or_(
        Notification.workspace_id.in_(workspaces.managed_by(user_id)),
        and_(Notification.workspace_id.is_(None),
             Notification.context_workspace_id.in_(workspaces.memberships(user_id)),
             _made_there(Notification.match_id, Match), _made_there(Notification.group_id, TrainingGroup),
             _made_there(Notification.sheet_id, Sheet),
             _made_there(Notification.self_assessment_id, SelfAssessment)))


def unread_count(db: Session, user_id: int) -> int:
    return db.scalar(select(func.count()).select_from(Notification).where(
        addressed_to(user_id), Notification.read_at.is_(None))) or 0


def bell_label(count: int) -> str:
    if count <= 0:
        return "Powiadomienia"
    few = count == 1 or (2 <= count % 10 <= 4 and not 12 <= count % 100 <= 14)
    return f"Powiadomienia: {count} {'nowe' if few else 'nowych'}"


def page_of(db: Session, user_id: int, requested: int) -> tuple[list[Notification], Page]:
    size = config.NOTIFICATION_PAGE_SIZE
    mine = addressed_to(user_id)
    pager = paginate(db.scalar(select(func.count()).select_from(Notification).where(mine)) or 0, requested, size)
    items = list(db.scalars(
        select(Notification).where(mine)
        .options(selectinload(Notification.actor), selectinload(Notification.match),
                 selectinload(Notification.group), selectinload(Notification.self_assessment),
                 selectinload(Notification.workspace),
                 selectinload(Notification.clip).selectinload(Clip.video).selectinload(Video.marks))
        .order_by(Notification.id.desc()).limit(size).offset(pager.offset)))
    return items, pager


def mark_read(notification: Notification) -> None:
    if notification.read_at is None:
        notification.read_at = utcnow()


def mark_all_read(db: Session, user_id: int) -> None:
    db.execute(update(Notification).where(addressed_to(user_id), Notification.read_at.is_(None))
               .values(read_at=utcnow()))


def target_of(notification: Notification) -> dict[str, int | None]:
    """The keyword arguments of `mark_target_read` that select everything the notification points at."""
    match notification.kind:
        case "rating" | "rating_changed" | "clip_comment":
            return {"clip_id": notification.clip_id}
        case "match_comment":
            return {"match_id": notification.match_id}
        case "group_added":
            return {"group_ids": [notification.group_id]}
        case "self_assessment":
            return {"self_assessment_id": notification.self_assessment_id}
        case "join_request":
            return {"workspace_id": notification.workspace_id}
        case _:
            return {"sheet_id": notification.sheet_id}


def mark_target_read(db: Session, user_id: int, *, context: int | None = None, clip_id: int | None = None,
                     match_id: int | None = None, sheet_id: int | None = None, self_assessment_id: int | None = None,
                     workspace_id: int | None = None, group_ids: Iterable[int] = ()) -> int:
    """One UPDATE; never commits. `match_id` means the match's own comments, not its clips' events. With no
    target nothing is marked. Only what happened in the `context` workspace is read, except for `workspace_id`, which
    names its own.
    """
    if clip_id is not None:
        target = Notification.clip_id == clip_id
    elif match_id is not None:
        target = (Notification.kind == "match_comment") & (Notification.match_id == match_id)
    elif sheet_id is not None:
        target = Notification.sheet_id == sheet_id
    elif self_assessment_id is not None:
        target = Notification.self_assessment_id == self_assessment_id
    elif workspace_id is not None:
        target = Notification.workspace_id == workspace_id
    elif ids := list(group_ids):
        target = Notification.group_id.in_(ids)
    else:
        return 0
    if workspace_id is None:
        target &= Notification.context_workspace_id == context
    return db.execute(update(Notification).where(
        Notification.recipient_id == user_id, Notification.read_at.is_(None), target)
        .values(read_at=utcnow())).rowcount


def target_url(notification: Notification) -> str:
    match notification.kind:
        case "rating" | "rating_changed":
            return f"/clips/{notification.clip_id}#oceny"
        case "clip_comment":
            return f"/clips/{notification.clip_id}#komentarze"
        case "match_comment":
            return f"/matches/{notification.match_id}#komentarze"
        case "group_added":
            return "/groups"
        case "self_assessment":
            return f"/self-assessments/{notification.self_assessment_id}"
        case "join_request":
            return f"/workspaces/{notification.workspace_id}"
        case _:
            return f"/sheets/{notification.sheet_id}"


def prune_notifications(db: Session) -> int:
    now = utcnow()
    removed = db.execute(delete(Notification).where(or_(
        Notification.created_at < now - timedelta(days=config.NOTIFICATION_UNREAD_KEEP_DAYS),
        (Notification.read_at.is_not(None))
        & (Notification.created_at < now - timedelta(days=config.NOTIFICATION_READ_KEEP_DAYS))))).rowcount
    db.commit()
    return removed
