"""Managing workspaces and their members: who may do what, what a removal leaves behind, switching and the account
without a workspace.
"""
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app import permissions, uploads
from app.models import (DEFAULT_WORKSPACE_ID, AuditEvent, AuthSession, GroupMember, Match, MatchOfficial, Notification,
                        TrainingGroup, UploadSession, User, Workspace, WorkspaceMember)
from app.storage import storage
from tests.conftest import login_client
from tests.helpers import join, make_match, make_upload, make_user

A, B = DEFAULT_WORKSPACE_ID, 2
SESSION = "/api/frontend/session"
SWITCH = "/api/frontend/session/workspace"


@pytest.fixture()
def w(db):
    """Workspace B with a coordinator, two coaches and two referees; `outsider` belongs to PZK only."""
    db.add(Workspace(id=B, name="RC 2026/27", self_assessment_form=True))
    db.commit()
    people = {}
    for key, roles in (("boss", ["admin"]), ("chief", []), ("coach", ["coach"]), ("coach2", ["coach"]),
                       ("ref", ["referee"]), ("ref2", ["referee"]), ("outsider", ["referee"])):
        people[key] = make_user(db, roles, email=f"{key}@example.com", name=f"Konto {key}")
        if key not in ("boss", "outsider"):
            join(db, people[key], B)
    db.get(Workspace, B).coordinator_id = people["chief"].id
    db.commit()
    db.expire_all()
    clients = {key: login_client(db, user) for key, user in people.items()}
    return SimpleNamespace(db=db, u=people, c=clients, ids={key: user.id for key, user in people.items()})


def member_url(w, who: str, action: str, workspace_id: int = B) -> str:
    return f"/workspaces/{workspace_id}/members/{w.ids[who]}/{action}"


def stored_roles(w, who: str, workspace_id: int = B):
    w.db.expire_all()
    member = w.db.get(WorkspaceMember, (workspace_id, w.ids[who]))
    return None if member is None else member.roles


def coordinator_of(w, workspace_id: int = B):
    w.db.expire_all()
    return w.db.get(Workspace, workspace_id).coordinator_id


def current_of(w, who: str):
    return w.c[who].get(SESSION).json()["user"]["workspace"]


# ---------------------------------------------------------------------------------------------------------------
# WS-01, WS-02

def test_an_administrator_creates_a_workspace_without_a_coordinator(w):
    r = w.c["boss"].post("/admin/workspaces", data={"name": "  Kurs   Łódź "})
    assert r.status_code == 201
    created = w.db.get(Workspace, r.json()["id"])
    assert (created.name, created.coordinator_id) == ("Kurs Łódź", None)
    listed = {row["name"]: row for row in w.c["boss"].get("/admin/workspaces").json()["items"]}
    assert listed["Kurs Łódź"] == {"id": created.id, "name": "Kurs Łódź", "coordinator": None, "members": 0,
                                   "archived": False, "self_assessment_form": False}
    assert listed["RC 2026/27"]["coordinator"] == "Konto chief" and listed["RC 2026/27"]["members"] == 5


@pytest.mark.parametrize("name", ["", "   ", "pzk", "kurs łódź", "x" * 101])
def test_a_workspace_name_is_required_short_and_unique(w, name):
    assert w.c["boss"].post("/admin/workspaces", data={"name": "Kurs Łódź"}).status_code == 201
    assert w.c["boss"].post("/admin/workspaces", data={"name": name}).status_code == 422


@pytest.mark.parametrize("who", ["chief", "coach", "ref", "outsider"])
def test_only_administrators_list_and_create_workspaces(w, who):
    assert w.c[who].get("/admin/workspaces").status_code == 403
    assert w.c[who].post("/admin/workspaces", data={"name": "Nowa"}).status_code == 403


def test_the_coordinator_becomes_an_active_member_and_can_be_changed(w):
    url = f"/workspaces/{B}/coordinator"
    assert w.c["boss"].post(url, data={"user_id": str(w.ids["outsider"])}).status_code == 200
    assert coordinator_of(w) == w.ids["outsider"]
    assert stored_roles(w, "outsider") == set()
    assert w.c["outsider"].get(f"/workspaces/{B}").status_code == 200
    assert stored_roles(w, "outsider", A) == {"referee"}, "the other membership is untouched"
    assert w.c["chief"].get(f"/workspaces/{B}").status_code == 403, "the previous one keeps only explicit roles"


@pytest.mark.parametrize("value", ["", "abc", "999999"])
def test_only_an_existing_active_account_becomes_coordinator_or_member(w, value):
    for path in ("coordinator", "members"):
        assert w.c["boss"].post(f"/workspaces/{B}/{path}", data={"user_id": value}).status_code == 422
    w.u["outsider"].is_active = False
    w.db.merge(w.u["outsider"])
    w.db.commit()
    for path in ("coordinator", "members"):
        r = w.c["boss"].post(f"/workspaces/{B}/{path}", data={"user_id": str(w.ids["outsider"])})
        assert r.status_code == 422
    assert coordinator_of(w) == w.ids["chief"]


def test_an_added_account_is_a_referee_and_is_added_once(w):
    url = f"/workspaces/{B}/members"
    assert w.c["boss"].post(url, data={"user_id": str(w.ids["outsider"])}).status_code == 200
    assert stored_roles(w, "outsider") == {"referee"}
    assert w.c["boss"].post(url, data={"user_id": str(w.ids["outsider"])}).status_code == 422


@pytest.mark.parametrize("who", ["chief", "coach"])
def test_managers_neither_add_accounts_nor_name_the_coordinator(w, who):
    for path in ("coordinator", "members"):
        assert w.c[who].post(f"/workspaces/{B}/{path}", data={"user_id": str(w.ids["outsider"])}).status_code == 403
    assert stored_roles(w, "outsider") is None


# ---------------------------------------------------------------------------------------------------------------
# Who sees what

@pytest.mark.parametrize("who", ["chief", "coach"])
def test_managers_see_members_of_their_workspace_and_nothing_about_other_accounts(w, who):
    r = w.c[who].get(f"/workspaces/{B}")
    page = r.json()
    assert {row["id"] for row in page["items"]} == {w.ids[k] for k in ("chief", "coach", "coach2", "ref", "ref2")}
    assert page["accounts"] is None
    assert "@example.com" not in r.text and "outsider" not in r.text


def test_an_administrator_sees_addresses_and_accounts_to_add(w):
    page = w.c["boss"].get(f"/workspaces/{B}").json()
    assert {row["email"] for row in page["items"]} >= {"chief@example.com", "ref@example.com"}
    assert {o["value"] for o in page["accounts"]["add"]} == {str(w.ids["boss"]), str(w.ids["outsider"])}
    assert len(page["accounts"]["coordinator"]) == len(w.ids)


def test_a_referee_does_not_see_the_members_and_an_outsider_not_the_workspace(w):
    assert w.c["ref"].get(f"/workspaces/{B}").status_code == 403
    assert w.c["ref"].post(member_url(w, "ref2", "remove")).status_code == 403
    assert w.c["outsider"].get(f"/workspaces/{B}").status_code == 404
    assert w.c["coach"].get(f"/workspaces/{A}").status_code == 404
    assert [current_of(w, who) is not None and w.c[who].get(SESSION).json()["user"]["can_see_members"]
            for who in ("chief", "coach", "ref", "boss")] == [True, True, False, True]


@pytest.mark.parametrize("action", ["coach", "referee", "remove"])
def test_an_account_outside_the_workspace_is_answered_like_a_missing_one(w, action):
    for who in ("chief", "coach", "boss"):
        outside = w.c[who].post(member_url(w, "outsider", action), data={"active": "1"})
        missing = w.c[who].post(f"/workspaces/{B}/members/999999/{action}", data={"active": "1"})
        assert (outside.status_code, outside.content) == (404, missing.content), who
    assert stored_roles(w, "outsider") is None


# ---------------------------------------------------------------------------------------------------------------
# WS-05: coach and referee roles

@pytest.mark.parametrize("who", ["chief", "boss"])
def test_the_coordinator_appoints_and_removes_coaches(w, who):
    assert w.c[who].post(member_url(w, "ref", "coach"), data={"active": "1"}).status_code == 200
    assert stored_roles(w, "ref") == {"coach", "referee"}
    assert w.c["ref"].get(f"/workspaces/{B}").status_code == 200
    assert w.c[who].post(member_url(w, "ref", "coach"), data={"active": "0"}).status_code == 200
    assert stored_roles(w, "ref") == {"referee"}


@pytest.mark.parametrize(("who", "target", "active"), [
    ("coach", "ref", "1"), ("coach", "coach2", "0"), ("coach", "coach", "0"), ("coach", "chief", "1"),
    ("chief", "chief", "1"), ("boss", "chief", "1"), ("ref", "ref2", "1")])
def test_who_may_not_change_the_coach_role(w, who, target, active):
    before = stored_roles(w, target)
    assert w.c[who].post(member_url(w, target, "coach"), data={"active": active}).status_code == 403
    assert stored_roles(w, target) == before


@pytest.mark.parametrize(("who", "target", "status"), [
    ("coach", "ref", 200), ("coach", "coach2", 200), ("coach", "coach", 200), ("chief", "chief", 200),
    ("boss", "chief", 200), ("coach", "chief", 403), ("ref", "ref2", 403)])
def test_who_sets_the_referee_role(w, who, target, status):
    had = "referee" in stored_roles(w, target)
    r = w.c[who].post(member_url(w, target, "referee"), data={"active": "0" if had else "1"})
    assert r.status_code == status
    assert ("referee" in stored_roles(w, target)) == (had if status == 403 else not had)


def test_the_page_offers_only_what_the_server_accepts(w):
    for who, user in (("chief", "chief"), ("coach", "coach"), ("boss", "boss")):
        items = {row["id"]: row for row in w.c[who].get(f"/workspaces/{B}").json()["items"]}
        workspace = w.db.get(Workspace, B)
        actor = w.db.get(User, w.ids[user])
        for row in items.values():
            member = w.db.get(User, row["id"])
            assert row["can_remove"] == permissions.can_remove_member(actor, workspace, member)
        offered = {key for key in ("chief", "coach", "coach2", "ref") if items[w.ids[key]]["can_remove"]}
        assert offered == {"chief": {"coach", "coach2", "ref"}, "coach": {"ref"},
                           "boss": {"chief", "coach", "coach2", "ref"}}[who]


# ---------------------------------------------------------------------------------------------------------------
# Removing a member

@pytest.mark.parametrize(("who", "target", "status"), [
    ("coach", "ref", 200), ("coach", "coach2", 403), ("coach", "coach", 403), ("coach", "chief", 403),
    ("chief", "coach", 200), ("chief", "ref", 200), ("chief", "chief", 403), ("boss", "chief", 200),
    ("ref", "ref2", 403)])
def test_who_may_remove_whom(w, who, target, status):
    assert w.c[who].post(member_url(w, target, "remove")).status_code == status
    assert (stored_roles(w, target) is None) == (status == 200)


def test_removing_the_coordinator_leaves_the_workspace_without_one(w):
    assert w.c["boss"].post(member_url(w, "chief", "remove")).status_code == 200
    assert coordinator_of(w) is None


def _group(w, name: str, coaches=(), referees=(), workspace_id: int = B) -> int:
    group = TrainingGroup(name=name, workspace_id=workspace_id, created_by=w.ids["boss"])
    group.members = [GroupMember(user_id=w.ids[k], role="coach") for k in coaches]
    group.members += [GroupMember(user_id=w.ids[k], role="referee") for k in referees]
    w.db.add(group)
    w.db.commit()
    return group.id


def _group_roles(w, group_id: int) -> dict[int, str]:
    w.db.expire_all()
    return {m.user_id: m.role for m in w.db.get(TrainingGroup, group_id).members}


def test_a_removed_member_leaves_the_groups_of_that_workspace_only(w):
    join(w.db, w.u["coach2"], A, B)
    led = _group(w, "Sama", coaches=["coach2"], referees=["ref"])
    taken = _group(w, "Z koordynatorem", coaches=["coach2"], referees=["chief"])
    shared = _group(w, "Wspólna", coaches=["coach2", "coach"])
    refereed = _group(w, "Sędziowana", coaches=["coach"], referees=["coach2"])
    elsewhere = _group(w, "PZK", coaches=["coach2"], workspace_id=A)

    notice = w.c["chief"].post(member_url(w, "coach2", "remove")).json()["notice"]

    assert _group_roles(w, led) == {w.ids["chief"]: "coach", w.ids["ref"]: "referee"}
    assert _group_roles(w, taken) == {w.ids["chief"]: "coach"}
    assert _group_roles(w, shared) == {w.ids["coach"]: "coach"}
    assert _group_roles(w, refereed) == {w.ids["coach"]: "coach"}
    assert _group_roles(w, elsewhere) == {w.ids["coach2"]: "coach"}
    assert "„Sama”" in notice and "„Z koordynatorem”" in notice and "Wspólna" not in notice
    assert w.c["chief"].get(f"/groups/{led}").status_code == 200


def test_without_a_coordinator_a_group_is_left_to_administrators(w):
    led = _group(w, "Sama", coaches=["coach2"], referees=["ref"])
    w.db.get(Workspace, B).coordinator_id = None
    w.db.commit()
    assert w.c["boss"].post(member_url(w, "coach2", "remove")).status_code == 200
    assert _group_roles(w, led) == {w.ids["ref"]: "referee"}


def test_a_group_coach_without_the_coach_role_no_longer_opens_the_group(w):
    group = _group(w, "Grupa", coaches=["coach2"], referees=["ref"])
    assert w.c["coach2"].get(f"/groups/{group}").status_code == 200
    w.c["chief"].post(member_url(w, "coach2", "coach"), data={"active": "0"})
    assert w.c["coach2"].get(f"/groups/{group}").status_code == 404
    assert w.c["coach2"].post(f"/groups/{group}/delete").status_code == 404
    assert [(g["name"], g["viewable"]) for g in w.c["coach2"].get("/groups").json()["items"]] == [("Grupa", False)]
    w.c["chief"].post(member_url(w, "coach2", "coach"), data={"active": "1"})
    assert w.c["coach2"].get(f"/groups/{group}").status_code == 200


def test_content_stays_and_the_removed_member_loses_it(w):
    match = make_match(w.db, officials=(("CC", w.u["ref"]), ("U1", "Gość")), created_by=w.u["ref"])
    match.workspace_id = B
    w.db.add(Notification(recipient_id=w.ids["ref"], kind="match_comment", actor_id=w.ids["coach"],
                          match_id=match.id, context_workspace_id=B))
    w.db.commit()
    assert w.c["ref"].get("/notifications/bell").json()["unread"] == 1
    assert w.c["ref"].post(SWITCH, data={"workspace_id": str(B)}).status_code == 200

    assert w.c["coach"].post(member_url(w, "ref", "remove")).status_code == 200

    w.db.expire_all()
    assert w.db.get(Match, match.id).workspace_id == B
    assert w.db.scalar(select(MatchOfficial.user_id).where(MatchOfficial.match_id == match.id,
                                                           MatchOfficial.function == "CC")) == w.ids["ref"]
    assert w.db.scalars(select(AuthSession.workspace_id).where(AuthSession.user_id == w.ids["ref"])).all() == [None]
    assert w.c["ref"].get(f"/api/frontend/matches/{match.id}").status_code == 404
    assert w.c["ref"].get("/notifications/bell").json()["unread"] == 0
    assert w.c["coach"].get(f"/api/frontend/matches/{match.id}").status_code == 200


def test_a_removal_discards_unfinished_uploads_of_that_workspace_only(w):
    join(w.db, w.u["ref"], A, B)
    here, there = (make_match(w.db, officials=(("CC", w.u["ref"]), ("U1", "Gość"))) for _ in range(2))
    here.workspace_id = B
    w.db.commit()
    gone = make_upload(w.db, w.u["ref"], here, upload_id="gone-" + "a" * 20, offset=5)
    loose = make_upload(w.db, w.u["ref"], here, upload_id="loose-" + "a" * 20)
    loose.match_id, loose.workspace_id = None, B
    done = make_upload(w.db, w.u["ref"], here, upload_id="done-" + "a" * 20, size=10, offset=10)
    kept = make_upload(w.db, w.u["ref"], there, upload_id="kept-" + "a" * 20)
    w.db.commit()
    gone, loose, done, kept = (up.id for up in (gone, loose, done, kept))

    assert w.c["chief"].post(member_url(w, "ref", "remove")).status_code == 200

    w.db.expire_all()
    left = set(w.db.scalars(select(UploadSession.id)))
    assert left == {done, kept}
    assert [storage.exists(uploads.part_key(key)) for key in (gone, loose, done, kept)] == [False, False, True, True]


# ---------------------------------------------------------------------------------------------------------------
# WS-07: switching

def test_the_session_lists_the_workspaces_to_switch_between(w):
    def listed(who):
        user = w.c[who].get(SESSION).json()["user"]
        return [item["name"] for item in user["workspaces"]], (user["workspace"] or {}).get("name")

    assert listed("ref") == (["RC 2026/27"], "RC 2026/27")
    assert listed("boss") == (["PZK", "RC 2026/27"], "PZK")
    join(w.db, w.u["ref"], A, B)
    assert listed("ref") == (["PZK", "RC 2026/27"], "PZK")


def test_switching_is_kept_in_the_session_and_changes_the_roles(w):
    join(w.db, w.u["coach"], A, B)
    w.db.get(WorkspaceMember, (A, w.ids["coach"])).role_rows = []
    w.db.commit()
    assert w.c["coach"].get(SESSION).json()["user"]["roles"] == []
    r = w.c["coach"].post(SWITCH, data={"workspace_id": str(B)})
    assert r.status_code == 200 and r.json()["user"]["roles"] == ["coach"]
    assert current_of(w, "coach")["id"] == B


@pytest.mark.parametrize("value", ["", "abc", "999999", str(A)])
def test_only_a_workspace_of_ones_own_can_be_selected(w, value):
    assert w.c["coach"].post(SWITCH, data={"workspace_id": value}).status_code == 404
    assert current_of(w, "coach")["id"] == B


def test_switching_needs_the_csrf_token(w):
    w.c["boss"].headers.pop("X-CSRF-Token")
    assert w.c["boss"].post(SWITCH, data={"workspace_id": str(B)}).status_code == 403


@pytest.mark.parametrize("kind", ["groups", "sheets", "self-assessments"])
def test_the_workspace_lookup_hides_what_the_page_hides(w, kind):
    """A member of the workspace still learns nothing about objects of others that they may not open."""
    from app import self_assessments, sheets

    match = make_match(w.db, officials=(("CC", w.u["ref"]), ("U1", "Gość")))
    match.workspace_id = B
    w.db.commit()
    if kind == "groups":
        ident = _group(w, "Cudza", coaches=["coach2"])
    elif kind == "sheets":
        ident = sheets.create(w.db, match, w.u["coach2"], B)[0].id
    else:
        ident = self_assessments.get_or_create(w.db, match, w.u["ref"], B)[0].id
    w.db.commit()
    assert w.c["coach"].get(f"/api/frontend/{kind}/{ident}/workspace").status_code == 404


# ---------------------------------------------------------------------------------------------------------------
# An account without a workspace

def test_an_account_without_a_workspace_signs_in_to_an_empty_session(w):
    join(w.db, w.u["ref"])
    user = w.c["ref"].get(SESSION).json()["user"]
    assert (user["workspaces"], user["workspace"], user["roles"]) == ([], None, [])
    assert not any(user[flag] for flag in ("can_create_match", "can_see_members", "can_see_self_assessments",
                                           "can_add_standalone_clip", "can_access_admin"))
    assert w.c["ref"].get("/api/frontend/matches").json()["items"] == []
    assert w.c["ref"].get(f"/workspaces/{B}").status_code == 404


# ---------------------------------------------------------------------------------------------------------------
# Audit log

def test_every_change_is_recorded(w):
    boss, chief = w.c["boss"], w.c["chief"]
    created = boss.post("/admin/workspaces", data={"name": "Nowa"}).json()["id"]
    boss.post(f"/workspaces/{created}/coordinator", data={"user_id": str(w.ids["chief"])})
    boss.post(f"/workspaces/{created}/members", data={"user_id": str(w.ids["outsider"])})
    boss.post(SWITCH, data={"workspace_id": str(created)})
    chief.post(member_url(w, "outsider", "coach", created), data={"active": "1"})
    chief.post(member_url(w, "outsider", "referee", created), data={"active": "0"})
    chief.post(member_url(w, "outsider", "remove", created))
    w.db.rollback()
    events = [(e.action, e.target) for e in w.db.scalars(select(AuditEvent).order_by(AuditEvent.id))]
    who = f"workspace {created}, user {w.ids['outsider']}"
    assert events == [
        ("workspace.create", f"workspace {created}"),
        ("workspace.coordinator", f"workspace {created}, user {w.ids['chief']}"),
        ("workspace.member_add", who),
        ("workspace.switch", f"workspace {created}"),
        ("workspace.coach", who), ("workspace.referee", who), ("workspace.member_remove", who)]
