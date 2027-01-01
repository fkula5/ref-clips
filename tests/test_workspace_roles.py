"""One account, coach in the first workspace and referee in the second: an action on an object takes the roles
from the object's workspace, an action without one from the current workspace. """
from types import SimpleNamespace

import pytest

from app import digest, permissions, referee_profile, workspaces
from app.models import Clip, Match, TrainingGroup, TrainingSet, Workspace, WorkspaceMember, WorkspaceMemberRole
from tests.helpers import JSON, give_roles, join, make_match, make_ready_video, make_user, mark_periods, tus_metadata
from tests.test_workspace_isolation import Caller, _clip
from tests.test_workspace_lists import select_workspace

COACHING, REFEREEING = 1, 2


@pytest.fixture()
def both(db):
    """The `dual` account plus, per workspace, a match of two other referees with a described clip and a set."""
    db.add(Workspace(id=REFEREEING, name="RC 2026/27", self_assessment_form=True))
    db.commit()
    dual = make_user(db, [], email="dual@x.pl", name="Dwie Role")
    give_roles(dual, ["coach"], COACHING)
    dual.set_member_roles(REFEREEING, ["referee"])
    db.commit()

    def world(workspace_id):
        owner = make_user(db, [], email=f"owner{workspace_id}@x.pl", name=f"Autor {workspace_id}")
        join(db, owner, workspace_id, roles=["referee"])
        match = make_match(db, officials=(("CC", owner), ("U1", "Gość")), created_by=owner)
        match.workspace_id = workspace_id
        training_set = TrainingSet(name=f"Zestaw {workspace_id}", workspace_id=workspace_id)
        db.add(training_set)
        db.commit()
        video = make_ready_video(db, match)
        mark_periods(db, video)
        clip = _clip(db, video, owner, match.official("CC").id, 100.0)
        return SimpleNamespace(workspace_id=workspace_id, owner=owner, match=match, video=video, clip=clip,
                               set=training_set)

    coaching, refereeing = world(COACHING), world(REFEREEING)
    caller = Caller(db, dual)

    def look_at(workspace_id):
        select_workspace(db, dual, workspace_id)

    look_at(COACHING)
    return SimpleNamespace(db=db, dual=dual, client=caller.main, coaching=coaching, refereeing=refereeing,
                           look_at=look_at)


def test_roles_are_those_of_the_asked_workspace(both):
    assert both.dual.roles_in(COACHING) == {"coach"} and both.dual.roles_in(REFEREEING) == {"referee"}
    assert both.dual.roles_in(99) == set() and both.dual.roles_anywhere() == {"coach", "referee"}
    assert not both.dual.is_admin


def test_object_rules_ignore_the_current_workspace(both):
    u, a, b = both.dual, both.coaching, both.refereeing
    for rule, coaching_only in (
        (lambda w: permissions.can_rate(u, w.clip.match.workspace_id), True),
        (lambda w: permissions.can_create_sheet(u, w.match.workspace_id), True),
        (lambda w: permissions.can_edit_set(u, w.set), True),
        (lambda w: permissions.can_add_clip_to_set(u, w.clip), True),
        (lambda w: permissions.can_describe_clip(u, w.clip), True),
        (lambda w: permissions.can_upload_to_match(u, w.match), True),
    ):
        assert rule(a) is coaching_only and rule(b) is not coaching_only


@pytest.mark.parametrize("current", [COACHING, REFEREEING])
def test_object_actions_take_the_roles_of_the_objects_workspace(both, current):
    both.look_at(current)
    client, a, b = both.client, both.coaching, both.refereeing

    # Ratings and sheets are written only where the object is being viewed.
    def offers_a_sheet(world):
        both.look_at(world.workspace_id)
        return client.get(f"/api/frontend/matches/{world.match.id}").json()["documents"]["can_start_sheet"]

    assert offers_a_sheet(a) is True and offers_a_sheet(b) is False

    def rate(world):
        return client.post(f"/clips/{world.clip.id}/rating", data={"verdict": "correct"}).status_code

    def sheet(world):
        return client.post(f"/matches/{world.match.id}/sheets").status_code

    def rename(world):
        return client.post(f"/sets/{world.set.id}/edit", data={"name": f"Inna nazwa {world.workspace_id}"}).status_code

    def add_to_set(world):
        return client.post(f"/clips/{world.clip.id}/sets", data={"set_id": str(world.set.id)}).status_code

    for action in (rate, sheet):
        both.look_at(current)
        elsewhere = a if current == REFEREEING else b
        assert action(elsewhere) == 409, action.__name__
        both.look_at(a.workspace_id)
        assert action(a) < 400, action.__name__
        both.look_at(b.workspace_id)
        assert action(b) == 403, action.__name__
    both.look_at(current)
    for action in (rename, add_to_set):
        assert action(a) < 400, action.__name__
        assert action(b) == 403, action.__name__
    for world, coach in ((a, True), (b, False)):
        both.look_at(world.workspace_id)
        clip = client.get(f"/api/frontend/clips/{world.clip.id}").json()
        assert clip["can_rate"] is coach and bool(clip["set_choices"]) is coach
        assert client.get(f"/sets/{world.set.id}").json()["can_edit"] is coach


def test_actions_without_an_object_take_the_roles_of_the_current_workspace(both):
    client, db = both.client, both.db
    creations = {
        "group": ("/groups", {"name": "Grupa"}, TrainingGroup, COACHING),
        "set": ("/sets", {"name": "Nowy zestaw"}, TrainingSet, COACHING),
    }
    for current in (COACHING, REFEREEING):
        both.look_at(current)
        for name, (url, data, model, allowed_in) in creations.items():
            r = client.post(url, data=data)
            if current == allowed_in:
                assert r.status_code < 400, (name, r.text)
                assert db.query(model).order_by(model.id.desc()).first().workspace_id == current
            else:
                assert r.status_code == 403, (name, r.text)
        referee = current == REFEREEING
        assert client.get("/matches/new", headers=JSON).status_code == 200
        assert (client.get("/self-assessments/new", headers=JSON).status_code == 200) is referee


def test_a_member_without_a_role_cannot_add_a_match_there(both):
    db = both.db
    db.query(WorkspaceMemberRole).filter_by(workspace_id=REFEREEING, user_id=both.dual.id).delete()
    db.commit()
    db.expire(both.dual)
    both.look_at(REFEREEING)
    before = db.query(Match).count()
    assert both.client.get("/matches/new", headers=JSON).status_code == 403
    assert both.client.post("/matches", data={}).status_code == 403
    assert db.query(Match).count() == before
    both.look_at(COACHING)
    assert both.client.get("/matches/new", headers=JSON).status_code == 200


def test_the_session_reports_the_roles_of_the_current_workspace(both):
    def session():
        return both.client.get("/api/frontend/session").json()["user"]

    coach = session()
    assert coach["roles"] == ["coach"]
    both.look_at(REFEREEING)
    referee = session()
    assert referee["roles"] == ["referee"]
    changed = {key for key in coach if coach[key] != referee[key]}
    assert "roles" in changed and coach["can_access_admin"] is referee["can_access_admin"] is False


def test_the_coordinator_counts_as_a_coach_in_their_workspace_only(both):
    db, b = both.db, both.refereeing
    db.get(Workspace, REFEREEING).coordinator_id = both.dual.id
    db.commit()
    db.expire_all()
    assert both.dual.roles_in(REFEREEING) == {"coach", "referee"}
    assert permissions.can_rate(both.dual, db.get(Clip, b.clip.id).match.workspace_id)
    candidates = db.scalars(workspaces.role_holder_ids(REFEREEING, "coach")).all()
    assert both.dual.id in candidates
    assert both.dual.id not in db.scalars(workspaces.role_holder_ids(COACHING, "referee")).all()


def test_a_pending_membership_grants_no_role(both):
    db, a = both.db, both.coaching
    db.get(WorkspaceMember, (COACHING, both.dual.id)).status = "pending"
    db.get(Workspace, COACHING).coordinator_id = both.dual.id
    db.commit()
    db.expire_all()
    assert both.dual.roles_in(COACHING) == set() and both.dual.roles_anywhere() == {"referee"}
    assert not permissions.can_rate(both.dual, db.get(Clip, a.clip.id).match.workspace_id)
    assert both.dual.id not in db.scalars(workspaces.role_holder_ids(COACHING, "coach")).all()


def test_a_referee_profile_and_the_digest_follow_the_memberships(both):
    db, dual = both.db, both.dual
    viewer = both.refereeing.owner
    assert referee_profile.referee_or_none(db, viewer, dual.id, COACHING) is None
    assert referee_profile.referee_or_none(db, viewer, dual.id, REFEREEING) == dual
    assert digest.default_for(dual.roles_anywhere()) == digest.default_for({"coach", "referee"})


def test_an_upload_is_checked_against_the_workspace_of_its_match(both):
    """A referee outside the crew may not upload to a match of the workspace where the other one is its coach."""
    both.look_at(REFEREEING)

    def create(world):
        meta = {"match_id": str(world.match.id), "content": "Q2", "filename": "q2.mp4"}
        return both.client.post("/uploads/", headers={"Tus-Resumable": "1.0.0", "Upload-Length": "10",
                                                          "Upload-Metadata": tus_metadata(**meta)}).status_code

    assert create(both.coaching) == 201
    assert create(both.refereeing) == 403
