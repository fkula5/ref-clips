"""Ratings, comments, sheets, self-assessments and notifications record the workspace they were made in: so far the
one of the match (or group) they belong to.
"""
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app import feedback, groups, notify, self_assessments, sheets
from app.models import (DEFAULT_WORKSPACE_ID, Clip, Comment, Notification, Rating, SelfAssessment, Sheet,
                        TrainingGroup, Workspace)
from tests.helpers import join, make_match, make_ready_video, make_user, mark_periods

B = 2


@pytest.fixture()
def w(db):
    """A match of the second workspace; `coach` and `ref` (its CC) belong to both workspaces."""
    db.add(Workspace(id=B, name="RC", self_assessment_form=True))
    db.commit()
    users = {name: make_user(db, (role,), email=f"{name}@example.com", name=name)
             for name, role in (("coach", "coach"), ("ref", "referee"))}
    for user in users.values():
        join(db, user, DEFAULT_WORKSPACE_ID, B)
    match = make_match(db, officials=(("CC", users["ref"]), ("U1", "Gość")), created_by=users["coach"])
    match.workspace_id = B
    db.commit()
    video = mark_periods(db, make_ready_video(db, match))
    clip = Clip(match_id=match.id, video_id=video.id, author_id=users["ref"].id, time_sec=170)
    db.add(clip)
    db.commit()
    return SimpleNamespace(db=db, match=match, clip=clip, **users)


def _noted(db) -> dict[str, set[int]]:
    found: dict[str, set[int]] = {}
    for note in db.scalars(select(Notification)):
        found.setdefault(note.kind, set()).add(note.context_workspace_id)
    return found


def test_every_writer_records_the_workspace_of_the_match(w):
    db = w.db
    rating = feedback.save_own_rating(db, w.clip, w.coach.id, "correct", "", workspace_id=B)
    feedback.edit_rating(db, rating, "incorrect", "", w.coach.id)
    on_clip = feedback.create_comment(db, w.coach.id, "Klip", clip_id=w.clip.id, workspace_id=B)
    on_match = feedback.create_comment(db, w.coach.id, "Mecz", match_id=w.match.id, workspace_id=B)
    sheet, _ = sheets.create(db, w.match, w.coach, B)
    sheets.save(db, sheet, {"difficulty": "normalny"}, publish=True)
    linked, _ = self_assessments.get_or_create(db, w.match, w.ref, B)
    loose = self_assessments.create_standalone(db, w.ref, B)
    group = TrainingGroup(name="G", workspace_id=B)
    db.add(group)
    db.flush()
    groups.add_member(db, group, w.coach.id, "coach", w.ref)
    groups.add_member(db, group, w.ref.id, "referee", w.coach)
    linked.status = "submitted"
    notify.self_assessment_submitted(db, linked)
    notify.join_requested(db, db.get(Workspace, B), make_user(db, email="new@example.com"))
    db.commit()

    rows = (rating, on_clip, on_match, sheet, linked, loose)
    assert [row.workspace_id for row in rows] == [B] * len(rows)
    assert _noted(db) == {kind: {B} for kind in (
        "rating", "rating_changed", "clip_comment", "match_comment", "sheet_published", "group_added",
        "self_assessment", "join_request")}


@pytest.mark.parametrize("make", [
    lambda w: Rating(clip_id=w.clip.id, coach_id=w.coach.id, verdict="correct"),
    lambda w: Comment(clip_id=w.clip.id, author_id=w.coach.id, body="x"),
    lambda w: Sheet(match_id=w.match.id, coach_id=w.coach.id),
    lambda w: SelfAssessment(match_id=w.match.id, user_id=w.ref.id),
    lambda w: SelfAssessment(match_id=None, user_id=w.ref.id),
    lambda w: Notification(recipient_id=w.ref.id, kind="match_comment", match_id=w.match.id),
], ids=["rating", "comment", "sheet", "self-assessment", "standalone", "notification"])
def test_a_write_without_a_workspace_fails(w, make):
    w.db.add(make(w))
    with pytest.raises(ValueError, match="workspace_id was not set"):
        w.db.flush()


def test_a_row_of_another_workspace_is_not_the_own_one(w):
    """The column decides, whatever match the row hangs on: such a row is neither found nor changed."""
    db = w.db
    rating = Rating(clip_id=w.clip.id, coach_id=w.coach.id, verdict="correct", workspace_id=DEFAULT_WORKSPACE_ID)
    sheet = Sheet(match_id=w.match.id, coach_id=w.coach.id, workspace_id=DEFAULT_WORKSPACE_ID)
    assessment = SelfAssessment(match_id=w.match.id, user_id=w.ref.id, workspace_id=DEFAULT_WORKSPACE_ID)
    db.add_all([rating, sheet, assessment])
    db.commit()
    assert self_assessments.own_in(w.match, w.ref, B) is None
    assert feedback.save_own_rating(db, w.clip, w.coach.id, "incorrect", "", workspace_id=B).id != rating.id
    assert sheets.create(db, w.match, w.coach, B)[0].id != sheet.id
    assert self_assessments.get_or_create(db, w.match, w.ref, B)[0].id != assessment.id
    db.commit()
    db.refresh(rating)
    assert rating.verdict == "correct"
