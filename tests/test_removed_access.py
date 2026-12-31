"""What stops working when an account loses its place in an organization: its public links and invite links, and what
an account without any membership is told.
"""
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app import invites, share
from app.main import app
from app.models import (DEFAULT_WORKSPACE_ID, Clip, Job, ShareLink, Tag, User, Workspace, WorkspaceInvite,
                        WorkspaceMember, WorkspaceRegistration)
from app.storage import storage
from app.timeutil import utcnow
from tests.conftest import login_client
from tests.helpers import category_named, join, make_match, make_ready_video, make_user, mark_periods

A, B = DEFAULT_WORKSPACE_ID, 2


@pytest.fixture()
def w(db):
    """A match with a cut clip and a ready recording in PZK (A) and in B. `coach` and `ref` belong to both, `chief`
    (the coordinator), `coach2` and `ref2` to B only, `boss` is a global administrator who also belongs to B.
    """
    db.add(Workspace(id=B, name="RC 2026/27"))
    db.commit()
    people = {}
    for key, roles in (("boss", ["admin"]), ("chief", []), ("coach", ["coach"]), ("coach2", ["coach"]),
                       ("ref", ["referee"]), ("ref2", ["referee"])):
        people[key] = make_user(db, roles, email=f"{key}@example.com", name=f"Konto {key}")
    for key in ("chief", "coach2", "ref2"):
        join(db, people[key], B)
    join(db, people["coach"], A, B)
    join(db, people["ref"], A, B)
    join(db, people["boss"], B)
    db.get(Workspace, B).coordinator_id = people["chief"].id
    db.commit()
    content = {}
    for ws in (A, B):
        match = make_match(db, officials=(("CC", people["ref"]), ("U1", "Kasia Żółć")), created_by=people["ref"])
        match.workspace_id = ws
        db.commit()
        video = mark_periods(db, make_ready_video(db, match))
        clip = Clip(match_id=match.id, video_id=video.id, author_id=people["ref"].id, time_sec=100.0,
                    category_id=category_named(db, "kroki"), status="cut")
        db.add(clip)
        db.commit()
        clip.clip_path, clip.clip_version = f"clips/{clip.id}_v1.mp4", 1
        with storage.open_write(clip.clip_path) as fh:
            fh.write(b"x" * 64)
        db.commit()
        content[ws] = SimpleNamespace(match=match, video=video, clip=clip)
    db.expire_all()
    clients = {key: login_client(db, user) for key, user in people.items()}
    return SimpleNamespace(db=db, u=people, c=clients, at=content, anon=TestClient(app),
                           ids={key: user.id for key, user in people.items()})


def public_links(w, who: str, workspace_id: int) -> list[tuple[int, str]]:
    """A clip link and a recording link of the account to the workspace's content: (id, code)."""
    content, user = w.at[workspace_id], w.db.get(User, w.ids[who])
    made = (share.create_link(w.db, user, [str(content.clip.id)], "7"),
            share.create_video_link(w.db, user, content.video, "7"))
    return [(link.id, code) for link, code in made]


def revoked(w, links) -> list[bool]:
    w.db.expire_all()
    return [w.db.get(ShareLink, link_id).revoked_at is not None for link_id, _ in links]


def opens(w, links) -> list[int]:
    return [w.anon.get(f"/s/{code}").status_code for _, code in links]


def remove(w, who: str, by: str = "chief"):
    r = w.c[by].post(f"/workspaces/{B}/members/{w.ids[who]}/remove")
    assert r.status_code == 200, r.text


def archive(w, workspace_id: int = B) -> None:
    w.db.get(Workspace, workspace_id).archived_at = utcnow()
    w.db.commit()


# ---------------------------------------------------------------------------------------------------------------
# Public links


@pytest.mark.parametrize("archived", [False, True])
def test_a_removal_revokes_the_persons_links_of_that_organization_only(w, archived):
    there, elsewhere = public_links(w, "ref", B), public_links(w, "ref", A)
    colleagues = public_links(w, "coach", B)
    if archived:
        archive(w)
    assert opens(w, there) == [200, 200]

    remove(w, "ref")

    assert revoked(w, there) == [True, True] and opens(w, there) == [404, 404]
    assert revoked(w, elsewhere) == [False, False] and opens(w, elsewhere) == [200, 200]
    assert revoked(w, colleagues) == [False, False]


@pytest.mark.parametrize("who", ["chief", "coach2", "boss"])
@pytest.mark.parametrize("archived", [False, True])
def test_managers_revoke_any_link_of_their_organization(w, who, archived):
    links = public_links(w, "ref", B)
    if archived:
        archive(w)
    clip_page = w.c[who].get(f"/api/frontend/clips/{w.at[B].clip.id}").json()
    assert [link["can_revoke"] for link in clip_page["sharing"]["links"]] == [True]
    for link_id, _ in links:
        assert w.c[who].post(f"/share-links/{link_id}/revoke").status_code == 204
    assert revoked(w, links) == [True, True]


@pytest.mark.parametrize("who,status", [("ref2", 403), ("coach2", 404)])
def test_others_revoke_no_foreign_link(w, who, status):
    # coach2 manages B only, so a link of PZK does not exist for them
    links = public_links(w, "ref", B if status == 403 else A)
    for link_id, _ in links:
        assert w.c[who].post(f"/share-links/{link_id}/revoke").status_code == status
    assert revoked(w, links) == [False, False]


# ---------------------------------------------------------------------------------------------------------------
# Invite links


def invite(w, who: str, workspace_id: int = B) -> int:
    row, _ = invites.create_link(w.db, w.db.get(Workspace, workspace_id), w.db.get(User, w.ids[who]))
    w.db.add(WorkspaceRegistration(invite_id=row.id, email=f"czeka{row.id}@example.com", token_hash=f"{row.id:064x}",
                                   expires_at=utcnow().replace(year=2100)))
    w.db.commit()
    return row.id


def invite_state(w, *invite_ids) -> list[str]:
    w.db.expire_all()
    result = []
    for invite_id in invite_ids:
        dead = w.db.get(WorkspaceInvite, invite_id).revoked_at is not None
        waiting = w.db.query(WorkspaceRegistration).filter_by(invite_id=invite_id).count()
        assert waiting == (0 if dead else 1), "unfinished registrations go with a revoked link"
        result.append("revoked" if dead else "live")
    return result


def test_a_removal_revokes_the_persons_invite_links_there_only(w):
    there, elsewhere, other = invite(w, "coach"), invite(w, "coach", A), invite(w, "coach2")
    remove(w, "coach")
    assert invite_state(w, there, elsewhere, other) == ["revoked", "live", "live"]


def test_losing_the_coach_role_revokes_the_invite_links_there(w):
    there, elsewhere = invite(w, "coach"), invite(w, "coach", A)
    r = w.c["chief"].post(f"/workspaces/{B}/members/{w.ids['coach']}/coach", data={"active": "0"})
    assert r.status_code == 200
    assert invite_state(w, there, elsewhere) == ["revoked", "live"]


def test_taking_the_referee_role_leaves_a_coachs_links(w):
    there = invite(w, "coach")
    r = w.c["chief"].post(f"/workspaces/{B}/members/{w.ids['coach']}/referee", data={"active": "0"})
    assert r.status_code == 200 and invite_state(w, there) == ["live"]


@pytest.mark.parametrize("coaches_too,expected", [(False, "revoked"), (True, "live")])
def test_a_replaced_coordinator_keeps_links_only_as_a_coach(w, coaches_too, expected):
    if coaches_too:
        w.db.get(User, w.ids["chief"]).set_member_roles(B, {"coach"})
        w.db.commit()
    link = invite(w, "chief")
    r = w.c["boss"].post(f"/workspaces/{B}/coordinator", data={"user_id": str(w.ids["ref2"])})
    assert r.status_code == 200 and invite_state(w, link) == [expected]


def test_a_removed_administrator_keeps_the_invite_links(w):
    link, shared = invite(w, "boss"), public_links(w, "boss", B)
    remove(w, "boss", by="boss")
    assert invite_state(w, link) == ["live"]
    assert revoked(w, shared) == [True, True], "their public links stop all the same"


def test_the_users_page_taking_the_coach_role_revokes_the_links(w):
    there, elsewhere = invite(w, "coach"), invite(w, "coach", A)
    # the page writes the roles of the administrator's current workspace, B
    r = w.c["boss"].post(f"/admin/users/{w.ids['coach']}/roles", data={"roles": ["referee"]})
    assert r.status_code == 200, r.text
    assert invite_state(w, there, elsewhere) == ["revoked", "live"]


def test_losing_the_administrator_role_revokes_what_no_other_role_covers(w):
    second = make_user(w.db, ["referee"], email="drugi@example.com", name="Drugi Admin")
    join(w.db, second, A, B)
    second.set_member_roles(A, {"referee"})
    second.set_member_roles(B, {"coach"})
    second.set_admin(True)
    w.db.commit()
    w.ids["second"] = second.id
    covered, not_covered = invite(w, "second", B), invite(w, "second", A)
    r = w.c["boss"].post(f"/admin/users/{second.id}/roles", data={"roles": ["coach"]})
    assert r.status_code == 200, r.text
    assert invite_state(w, covered, not_covered) == ["live", "revoked"]


@pytest.mark.parametrize("who", ["coach", "boss2"])
def test_deactivating_an_account_revokes_all_its_invite_links(w, who):
    if who == "boss2":
        extra = make_user(w.db, ["admin"], email="boss2@example.com", name="Konto boss2")
        w.ids["boss2"] = extra.id
    links = [invite(w, who, B), invite(w, who, A)]
    other = invite(w, "coach2")
    archive(w)
    r = w.c["boss"].post(f"/admin/users/{w.ids[who]}/active", data={"active": "0"})
    assert r.status_code == 200, r.text
    assert invite_state(w, *links, other) == ["revoked", "revoked", "live"]


# ---------------------------------------------------------------------------------------------------------------
# An account without a membership


def shared_names(client) -> tuple:
    library = client.get("/api/frontend/clips").json()
    return (library["tags"], library["options"]["category_id"],
            client.get("/api/frontend/matches").json()["levels"], client.get("/api/status").json()["jobs"])


@pytest.mark.parametrize("state", ["none", "pending"])
def test_an_account_without_a_membership_gets_no_shared_names_or_job_counts(w, state):
    w.db.add_all([Tag(code="DW", name="Double whistle", position=10), Job(type="cut", status="pending")])
    newcomer = make_user(w.db, ["referee"], email="nowa@example.com", name="Nowa Osoba")
    newcomer.member_rows.clear()
    if state == "pending":
        newcomer.member_rows.append(WorkspaceMember(workspace_id=B, status="pending"))
    w.db.commit()

    assert shared_names(login_client(w.db, newcomer)) == ([], [], [], {})
    for who in ("ref", "boss"):
        tags, categories, levels, jobs = shared_names(w.c[who])
        assert tags and categories and levels == ["II liga"] and jobs == {"pending": 1}, who
