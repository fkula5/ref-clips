"""Shared matches (docs/workspaces.md). With the switch on, a match shows in its home workspace
(`matches.workspace_id`) and in every workspace where a crew official with an account has an active membership,
computed live. With it off, every answer here is "the home workspace only".
"""
from __future__ import annotations

from pydantic import TypeAdapter, ValidationError
from sqlalchemy import inspect, or_, select, tuple_, union
from sqlalchemy.orm import aliased, object_session

from app import config
from app.models import (Clip, Comment, Match, MatchOfficial, Rating, SelfAssessment, SelfAssessmentClip, Sheet,
                        TrainingSet, TrainingSetClip, Video, WorkspaceMember)

HOME_ONLY_MESSAGE = "Tę operację można wykonać tylko w organizacji, do której należy ten mecz."

# Writes a workspace that only sees a match may make on it: each touches that workspace's own rows alone.
OWN_ROW_WRITES = frozenset({
    ("POST", "/clips/{clip_id}/rating"),
    ("POST", "/clips/{clip_id}/ratings/{rating_id}/edit"),
    ("POST", "/clips/{clip_id}/ratings/{rating_id}/delete"),
    ("POST", "/clips/{clip_id}/comments"),
    ("POST", "/clips/{clip_id}/comments/{comment_id}/edit"),
    ("POST", "/clips/{clip_id}/comments/{comment_id}/delete"),
    ("POST", "/matches/{match_id}/comments"),
    ("POST", "/matches/{match_id}/comments/{comment_id}/edit"),
    ("POST", "/matches/{match_id}/comments/{comment_id}/delete"),
    ("POST", "/matches/{match_id}/sheets"),
    ("POST", "/matches/{match_id}/self-assessments"),
    ("POST", "/clips/{clip_id}/sets"),
})


_PATH_ID = TypeAdapter(int)


def path_id(value) -> int | None:
    """Reads a path parameter exactly as the route will: "1.0", "+1" and " 1" are all 1."""
    try:
        return _PATH_ID.validate_python(value)
    except ValidationError:
        return None


def enabled() -> bool:
    return config.SHARED_MATCHES


def history_notice() -> dict:
    """For the join and approval screens, which say that the organization will see a referee's whole match history."""
    return {"shares_history": True} if enabled() else {}


def shown_in(workspace):
    """SQL condition on `Match`: it shows in `workspace`, an id or a column."""
    home = Match.workspace_id == workspace
    if not enabled():
        return home
    official, member = aliased(MatchOfficial), aliased(WorkspaceMember)
    crews = (select(official.match_id, member.workspace_id)
             .join(member, member.user_id == official.user_id).where(member.status == "active"))
    return or_(home, Match.standalone.is_(False) & tuple_(Match.id, workspace).in_(crews))


def shown_to(match: Match) -> set[int]:
    """The workspaces the match shows in."""
    found = {match.workspace_id}
    if enabled() and not match.standalone:
        crew = [o.user_id for o in match.officials if o.user_id is not None]
        if crew:
            found.update(object_session(match).scalars(select(WorkspaceMember.workspace_id).where(
                WorkspaceMember.user_id.in_(crew), WorkspaceMember.status == "active")))
    return found


def at_home(match: Match, context: int | None) -> bool:
    """Whether what only the home workspace may do is possible while `context` is viewed. A clip without a match
    is not shared, so the viewed workspace does not matter for it.
    """
    return not enabled() or match.standalone or match.workspace_id == context


def is_shared(match: Match, context: int | None) -> bool:
    """Whether the interface marks the match as another organization's."""
    return not at_home(match, context)


def _home_of(obj: Match | Video | Clip) -> int:
    return obj.workspace_id if isinstance(obj, Match) else obj.match.workspace_id


def row_workspaces(obj: Match | Video | Clip):
    """Subquery of the workspaces with rows that deleting `obj` would delete or change."""
    match obj:
        case Match():
            clips = select(Clip.id).where(Clip.match_id == obj.id)
        case Video():
            clips = select(Clip.id).where(Clip.video_id == obj.id)
        case _:
            clips = [obj.id]
    found = [
        select(Rating.workspace_id).where(Rating.clip_id.in_(clips)),
        select(Comment.workspace_id).where(Comment.clip_id.in_(clips)),
        select(TrainingSet.workspace_id).join(TrainingSetClip, TrainingSetClip.set_id == TrainingSet.id)
        .where(TrainingSetClip.clip_id.in_(clips)),
        select(SelfAssessment.workspace_id)
        .join(SelfAssessmentClip, SelfAssessmentClip.self_assessment_id == SelfAssessment.id)
        .where(SelfAssessmentClip.clip_id.in_(clips)),
    ]
    if isinstance(obj, Match):
        found += [select(model.workspace_id).where(model.match_id == obj.id)
                  for model in (Comment, Sheet, SelfAssessment)]
    rows = union(*found).subquery()
    return select(rows.c.workspace_id)


def may_delete(user, obj: Match | Video | Clip) -> bool:
    """With rows of another workspace only the home workspace's coaches and administrators delete. Holds with the
    switch off too: rows written while it was on stay.
    """
    home = _home_of(obj)
    if user.roles_in(home) & {"admin", "coach"}:
        return True
    if inspect(obj).transient:  # never saved, so nobody has written on it
        return True
    rows = row_workspaces(obj).subquery()
    return object_session(obj).scalar(
        select(rows.c.workspace_id).where(rows.c.workspace_id != home).limit(1)) is None
