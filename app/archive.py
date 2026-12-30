"""An archived workspace is read-only for everybody, administrators included, and nothing in it is deleted.

Both halves of the enforcement are here:
- every write the ORM makes to a row of a workspace is checked, so a route, a worker step or a command that knows
  nothing about archiving is refused too, and a table nobody has classified fails the tests;
- a state-changing request that names an object of an archived workspace in its path is refused before the route
  runs, so nothing else happens on the way to that write.
`EXEMPT_ROUTES` switches both off for the requests listed there. Files are only ever removed after the database has
accepted the change, which is what makes the first half protect them.
"""
from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from contextlib import contextmanager

from fastapi import Depends, HTTPException, Request
from sqlalchemy import Select, event, false, func, inspect, select, update
from sqlalchemy.orm import Session, object_session

from app import permissions, workspaces
from app.db import Base, get_db
from app.models import (DEFAULT_WORKSPACE_ID, Clip, Comment, Match, MatchScoresheet, PeriodMark, Rating,
                        SelfAssessment, ShareLink, ShareLinkClip, Sheet, SheetRow, TrainingGroup, TrainingSet,
                        UploadSession, Video, Workspace)

MESSAGE = "Organizacja jest zarchiwizowana: można ją tylko przeglądać, niczego nie można w niej zmienić."
_ALLOWED = "archived_writes_allowed"


class ArchivedError(HTTPException):
    def __init__(self):
        super().__init__(403, MESSAGE)


EXEMPT_ROUTES: dict[tuple[str, str], str] = {
    ("POST", "/share-links/{link_id}/revoke"): "revoking a public link only takes access away",
    ("POST", "/workspaces/{workspace_id}/invites/{invite_id}/revoke"): "revoking an invite link only takes access away",
    ("POST", "/workspaces/{workspace_id}/members/{user_id}/remove"): "removing a member only takes access away",
    ("POST", "/workspaces/{workspace_id}/requests/{user_id}/reject"): "rejecting a join request only refuses access",
    ("POST", "/workspaces/{workspace_id}/restore"): "the way out of the archive, for global administrators",
    ("POST", "/api/videos/{video_id}/watch"): "watching together is playing: the room lives in memory only",
}


def ids() -> Select:
    """Subquery: the archived workspaces."""
    return select(Workspace.id).where(Workspace.archived_at.is_not(None))


def match_ids() -> Select:
    """Subquery: their matches."""
    return select(Match.id).where(Match.workspace_id.in_(ids()))


def is_archived(db: Session, workspace_id: int | None) -> bool:
    return db.scalar(ids().where(Workspace.id == workspace_id)) is not None


def require_live(db: Session, workspace_id: int | None) -> None:
    if is_archived(db, workspace_id):
        raise ArchivedError


def writable(db: Session, obj) -> bool:
    """For the flags that tell the interface which actions to offer."""
    return not is_archived(db, workspaces.workspace_of(db, obj))


@contextmanager
def writes_allowed(db: Session):
    """For bookkeeping that restores how things were. Flush or commit inside the block."""
    previous = db.info.get(_ALLOWED, False)
    db.info[_ALLOWED] = True
    try:
        yield
    finally:
        db.info[_ALLOWED] = previous


# ---------------------------------------------------------------------------------------------------------------
# Writes. A resolver takes the columns of one row and gives the workspaces the row belongs to.

Resolver = Callable[[Mapping], "Select | Iterable[int]"]


def _own(column: str) -> Resolver:
    return lambda row: [row[column] or DEFAULT_WORKSPACE_ID]


def _match(column: str = "match_id") -> Resolver:
    return lambda row: select(Match.workspace_id).where(Match.id == row[column])


def _clip(column: str = "clip_id") -> Resolver:
    return lambda row: select(Match.workspace_id).join(Clip, Clip.match_id == Match.id).where(Clip.id == row[column])


def _video(column: str = "video_id") -> Resolver:
    return lambda row: select(Match.workspace_id).join(Video, Video.match_id == Match.id).where(Video.id == row[column])


def _sheet(row: Mapping) -> Select:
    return select(Match.workspace_id).join(Sheet, Sheet.match_id == Match.id).where(Sheet.id == row["sheet_id"])


def _match_or_own(row: Mapping):
    """Their own column only counts while there is no match."""
    return _match()(row) if row["match_id"] else _own("workspace_id")(row)


def _share_link(row: Mapping) -> Select:
    if row["video_id"]:
        return _video()(row)
    return (select(Match.workspace_id).join(Clip, Clip.match_id == Match.id)
            .join(ShareLinkClip, ShareLinkClip.clip_id == Clip.id).where(ShareLinkClip.link_id == row["id"]))


GUARDED: dict[str, Resolver] = {
    "workspaces": lambda row: [row["id"]] if row["id"] else [],  # a new one has no id yet
    "workspace_members": _own("workspace_id"),
    "workspace_member_roles": _own("workspace_id"),
    "workspace_invites": _own("workspace_id"),
    "matches": _own("workspace_id"),
    "match_officials": _match(),
    "match_scoresheets": _match(),
    "videos": _match(),
    "period_marks": _video(),
    "upload_sessions": _match_or_own,
    "clips": _match(),
    "clip_tags": _clip(),
    "ratings": _clip(),
    "comments": lambda row: _clip()(row) if row["clip_id"] else _match()(row),
    "sheets": _match(),
    "sheet_columns": _sheet,
    "sheet_rows": _sheet,
    "sheet_cells": lambda row: (select(Match.workspace_id).join(Sheet, Sheet.match_id == Match.id)
                                .join(SheetRow, SheetRow.sheet_id == Sheet.id).where(SheetRow.id == row["row_id"])),
    "self_assessments": _match_or_own,
    "self_assessment_clips": lambda row: (
        select(func.coalesce(Match.workspace_id, SelfAssessment.workspace_id))
        .select_from(SelfAssessment).outerjoin(Match, Match.id == SelfAssessment.match_id)
        .where(SelfAssessment.id == row["self_assessment_id"])),
    "training_groups": _own("workspace_id"),
    "group_members": lambda row: select(TrainingGroup.workspace_id).where(TrainingGroup.id == row["group_id"]),
    "training_sets": _own("workspace_id"),
    "training_set_clips": lambda row: select(TrainingSet.workspace_id).where(TrainingSet.id == row["set_id"]),
    "training_set_groups": lambda row: select(TrainingSet.workspace_id).where(TrainingSet.id == row["set_id"]),
    "share_links": _share_link,
    "share_link_clips": _clip(),
}

UNGUARDED: dict[str, str] = {
    **dict.fromkeys(("users", "user_roles", "invites", "sessions", "login_attempts", "password_reset_requests"),
                    "accounts and signing in are global"),
    **dict.fromkeys(("categories", "leagues", "tags", "sheet_elements", "settings"),
                    "shared by all workspaces; what a change would rewrite in a workspace is guarded"),
    **dict.fromkeys(("notifications", "email_preferences"), "concerns the recipient alone"),
    **dict.fromkeys(("audit_events", "upload_rejections"), "logs"),
    "jobs": "the worker's queue: what a job would change is guarded",
    "workspace_registrations": "an unconfirmed address, not yet anything of the workspace",
}

# Changes to these columns alone are not changes to the content.
FREE_COLUMNS: dict[str, set[str]] = {
    "workspaces": {"archived_at"},
    "videos": {"proxy_bytes"},  # a cached file size, filled in when the disk page is read
    "share_links": {"view_count"},  # public links keep working
}


def _check(connection, table: str, rows: Iterable[Mapping]) -> None:
    # Takes SQLite's write lock first, so that nothing can be archived between the check and the write.
    connection.execute(update(Workspace.__table__).where(false()).values(id=Workspace.__table__.c.id))
    archived = set(connection.scalars(ids()))
    if not archived:
        return
    for row in rows:
        found = GUARDED[table](row)
        if isinstance(found, Select):
            found = connection.scalars(found)
        if archived.intersection(found):
            raise ArchivedError


def _on_write(mapper, connection, target) -> None:
    table = mapper.local_table.name
    session = object_session(target)
    if table in GUARDED and not session.info.get(_ALLOWED):
        _check(connection, table, [{column.key: getattr(target, column.key) for column in mapper.columns}])


def _on_update(mapper, connection, target) -> None:
    if not object_session(target).is_modified(target):
        return
    changed = {attr.key for attr in inspect(target).attrs if attr.history.has_changes()}
    if not changed <= FREE_COLUMNS.get(mapper.local_table.name, set()):
        _on_write(mapper, connection, target)


def _on_statement(state) -> None:
    """Bulk statements (`db.execute(update(...))`) bypass the events above."""
    if not (state.is_insert or state.is_update or state.is_delete) or state.session.info.get(_ALLOWED):
        return
    statement = state.statement
    table = statement.table
    if table.name not in GUARDED:
        return
    connection = state.session.connection()
    if state.is_insert:  # its rows cannot be told apart here
        if connection.scalar(ids().limit(1)) is not None:
            raise ArchivedError
        return
    if state.is_update:
        values = {getattr(key, "key", key) for key in statement._values or ()}
        if values and values <= FREE_COLUMNS.get(table.name, set()):
            return
    _check(connection, table.name, connection.execute(select(table).where(*statement._where_criteria)).mappings())


event.listen(Base, "before_insert", _on_write, propagate=True)
event.listen(Base, "before_delete", _on_write, propagate=True)
event.listen(Base, "before_update", _on_update, propagate=True)
event.listen(Session, "do_orm_execute", _on_statement)


# ---------------------------------------------------------------------------------------------------------------
# Requests

PATH_OBJECTS = {
    "workspace_id": Workspace, "match_id": Match, "video_id": Video, "mark_id": PeriodMark, "clip_id": Clip,
    "comment_id": Comment, "rating_id": Rating, "scoresheet_id": MatchScoresheet, "link_id": ShareLink,
    "upload_id": UploadSession, "set_id": TrainingSet, "group_id": TrainingGroup, "sheet_id": Sheet,
    "self_assessment_id": SelfAssessment,
}


def _workspaces_seen(db: Session, user, obj) -> set[int]:
    """The workspaces of an object, or nothing when the route would answer that there is no such object: the
    refusal must not reveal more than that.
    """
    if isinstance(obj, Workspace):
        return {obj.id} if workspaces.is_member(db, user, obj.id) else set()
    hidden = (
        not workspaces.can_access(db, user, obj)
        or isinstance(obj, UploadSession) and obj.user_id != user.id
        or isinstance(obj, Sheet) and not permissions.can_view_sheet(user, obj)
        or isinstance(obj, SelfAssessment) and not permissions.can_view_self_assessment(user, obj)
        or isinstance(obj, TrainingGroup) and not permissions.can_view_group(user, obj))
    return set() if hidden else workspaces.workspaces_of(db, obj)


def guard_request(request: Request, db: Session = Depends(get_db)) -> None:
    """Part of `auth.PROTECTED`, after the user is known."""
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return
    route = request.scope.get("route")
    if (request.method, getattr(route, "path", None)) in EXEMPT_ROUTES:
        db.info[_ALLOWED] = True
        return
    user = request.state.user
    for name, value in request.path_params.items():
        model = PATH_OBJECTS.get(name)
        if model is None or not (model is UploadSession or str(value).isdigit()):
            continue
        obj = db.get(model, value if model is UploadSession else int(value))
        if obj is not None and any(is_archived(db, ws) for ws in _workspaces_seen(db, user, obj)):
            raise ArchivedError
