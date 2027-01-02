"""Shared matches (docs/workspaces.md), with the switch off and on.

The match of organization A has two crew referees: one of A and one who belongs to B only. With the switch on it
shows in B too. The access matrix over every route is in test_workspace_isolation.py, the separation of ratings,
comments, sheets and self-assessments in test_org_row_isolation.py.
"""
from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import event, func, select

from app import archive, config, digest, sharing, watch
from app.models import (DEFAULT_WORKSPACE_ID as A, Clip, Comment, GroupMember, Match, Notification, Rating, ShareLink,
                        TrainingGroup, TrainingSetClip, Video, Workspace, WorkspaceMember)
from app.storage import storage
from app.timeutil import utcnow
from tests.conftest import login_client
from tests.helpers import (join, make_match, make_ready_video, make_standalone_clip, make_user, mark_periods,
                           tus_create)

B = 2


def _clip(db, video, author, time_sec, *, described=True) -> Clip:
    long_ago = utcnow() - timedelta(hours=2)
    clip = Clip(match_id=video.match_id, video_id=video.id, author_id=author.id,
                official_id=video.match.official("CC").id, time_sec=time_sec, created_at=long_ago,
                described_at=utcnow() - timedelta(minutes=5) if described else None,
                described_by_id=author.id if described else None)
    db.add(clip)
    db.commit()
    if described:
        clip.clip_path, clip.clip_version, clip.status = f"clips/{clip.id}_v1.mp4", 1, "cut"
        with storage.open_write(clip.clip_path) as fh:
            fh.write(b"clip")
        db.commit()
    return clip


@pytest.fixture()
def w(db):
    watch.registry.rooms.clear()
    db.add(Workspace(id=B, name="RC 2026/27", self_assessment_form=True))
    db.commit()

    def user(key, *spaces, roles, name):
        found = make_user(db, [], email=f"{key}@example.com", name=name)
        join(db, found, *spaces, roles=roles)
        return found

    boss = make_user(db, ["admin"], email="boss@example.com", name="Boss")
    join(db, boss, A, B, roles=("coach", "referee"))
    home_coach = user("home-coach", A, roles=("coach",), name="Szkoleniowiec Domowy")
    home_ref = user("home-ref", A, roles=("referee",), name="Sędzia Domowy")
    guest = user("guest", B, roles=("referee",), name="Sędzia Gość")
    guest_coach = user("guest-coach", B, roles=("coach",), name="Szkoleniowiec Gości")

    match = make_match(db, officials=(("CC", guest), ("U1", home_ref)), created_by=home_ref)
    video = mark_periods(db, make_ready_video(db, match))
    video.created_by = home_ref.id
    db.commit()
    clip = _clip(db, video, home_ref, 170)
    other = make_match(db, officials=(("CC", home_ref), ("U1", "Ktoś Obcy")), created_by=home_coach)
    loose = make_standalone_clip(db, home_coach, referee=guest)

    home_group = TrainingGroup(name="Grupa A", workspace_id=A, members=[
        GroupMember(user_id=home_coach.id, role="coach"), GroupMember(user_id=home_ref.id, role="referee")])
    guest_group = TrainingGroup(name="Grupa B", workspace_id=B, members=[
        GroupMember(user_id=guest_coach.id, role="coach"), GroupMember(user_id=guest.id, role="referee")])
    db.add_all([home_group, guest_group])
    db.commit()
    yield SimpleNamespace(db=db, boss=boss, home_coach=home_coach, home_ref=home_ref, guest=guest,
                          guest_coach=guest_coach, match=match, video=video, clip=clip, other=other, loose=loose,
                          home_group=home_group, guest_group=guest_group)
    watch.registry.rooms.clear()


@pytest.fixture(params=[False, True], ids=["off", "on"])
def switch(w, request, monkeypatch):
    monkeypatch.setattr(config, "SHARED_MATCHES", request.param)
    return request.param


@pytest.fixture()
def shared(w, monkeypatch):
    monkeypatch.setattr(config, "SHARED_MATCHES", True)
    return w


def client(w, user, workspace_id):
    found = login_client(w.db, user)
    r = found.post("/api/frontend/session/workspace", data={"workspace_id": str(workspace_id)})
    assert r.status_code == 200, r.text
    return found


def ids(response) -> list[int]:
    assert response.status_code == 200, response.text
    return [item["id"] for item in response.json()["items"]]


def count(w, model, *where) -> int:
    w.db.expire_all()
    return w.db.scalar(select(func.count()).select_from(model).where(*where))


# ---------------------------------------------------------------------------------------------------------------
# Where the match shows


def test_lists(w, switch):
    coach = client(w, w.guest_coach, B)
    matches = coach.get("/api/frontend/matches").json()["items"]
    clips = coach.get("/api/frontend/clips").json()["items"]
    if not switch:
        assert matches == [] and clips == []
        assert coach.get(f"/api/frontend/matches/{w.match.id}").status_code == 404
        assert coach.get(f"/api/frontend/clips/{w.clip.id}").status_code == 404
    else:
        # neither the match without a crew member of B nor the clip without a match
        assert [(m["id"], m["shared"]) for m in matches] == [(w.match.id, True)]
        assert [(c["id"], c["shared"], c["shareable"]) for c in clips] == [(w.clip.id, True, False)]
        assert coach.get(f"/api/frontend/matches/{w.other.id}").status_code == 404
        assert coach.get(f"/api/frontend/clips/{w.loose.id}").status_code == 404
    home = client(w, w.home_coach, A)
    found = home.get("/api/frontend/matches").json()["items"]
    assert {(m["id"], m["shared"]) for m in found} == {(w.match.id, False), (w.other.id, False)}
    assert {c["shared"] for c in home.get("/api/frontend/clips").json()["items"]} == {False}


def test_filters_and_pickers(w, switch):
    coach = client(w, w.guest_coach, B)
    listing = coach.get("/api/frontend/matches").json()
    names = {p["label"] for p in listing["people"]}
    options = coach.get("/api/frontend/clips").json()["options"]
    shown = [w.match.id] if switch else []
    assert [o["value"] for o in options["match_id"]] == [str(i) for i in shown]
    assert ("Sędzia Domowy" in names) is switch and "Ktoś Obcy" not in names
    assert [g["label"] for g in listing["groups"]] == ["Grupa B"]
    for query, found in (({"person": f"u{w.guest.id}"}, shown), ({"group": w.guest_group.id}, shown),
                         ({"group": w.home_group.id}, [])):
        assert ids(coach.get("/api/frontend/matches", params=query)) == found, query
    assert ids(coach.get("/api/frontend/clips", params={"group": w.home_group.id})) == []
    assert ids(coach.get("/api/frontend/clips", params={"group": w.guest_group.id})) == (
        [w.clip.id] if switch else [])


def test_profile_group_activity_and_review_queue(w, switch):
    coach = client(w, w.guest_coach, B)
    profile = coach.get(f"/referees/{w.guest.id}", params={"range": "all"}).json()
    assert [(m["id"], m["shared"]) for m in profile["matches"]] == ([(w.match.id, True)] if switch else [])
    # The activity of a referee of the group counts what they did on a shared match, made in its home.
    w.clip.author_id = w.clip.described_by_id = w.guest.id
    w.db.commit()
    group = coach.get(f"/groups/{w.guest_group.id}").json()
    row, = group["activity"]
    assert (row["markers"], row["described"]) == ((1, 1) if switch else (0, 0))
    assert group["review_count"] == (1 if switch else 0)
    assert ids(coach.get(f"/groups/{w.guest_group.id}/review")) == ([w.clip.id] if switch else [])
    home = client(w, w.home_coach, A).get(f"/groups/{w.home_group.id}").json()
    assert home["review_count"] == 1  # home_ref's matches, the shared one among them


def test_deactivated_accounts_still_share(shared):
    shared.guest.is_active = False
    shared.db.commit()
    assert ids(client(shared, shared.guest_coach, B).get("/api/frontend/matches")) == [shared.match.id]


def test_a_pending_membership_shares_nothing(shared):
    w = shared
    member = w.db.get(WorkspaceMember, (B, w.guest.id))
    member.status = "pending"
    w.db.commit()
    coach = client(w, w.guest_coach, B)
    assert ids(coach.get("/api/frontend/matches")) == []
    assert coach.get(f"/api/frontend/matches/{w.match.id}").status_code == 404
    assert client(w, w.boss, B).post(f"/workspaces/{B}/requests/{w.guest.id}/approve").status_code == 200
    assert ids(coach.get("/api/frontend/matches")) == [w.match.id]


def test_the_match_leaves_with_the_last_crew_member_and_returns_with_them(shared):
    w = shared
    coach = client(w, w.guest_coach, B)
    assert coach.post(f"/clips/{w.clip.id}/rating", data={"verdict": "correct"}).status_code == 204
    assert coach.post(f"/clips/{w.clip.id}/sets", data={"new_name": "Nasz"}).status_code == 200
    set_id, = [s["id"] for s in coach.get("/sets").json()["items"]]
    admin = client(w, w.boss, B)
    assert admin.post(f"/workspaces/{B}/members/{w.guest.id}/remove").status_code == 200

    assert ids(coach.get("/api/frontend/matches")) == []
    assert coach.get(f"/api/frontend/clips/{w.clip.id}").status_code == 404
    assert coach.get(f"/clips/{w.clip.id}/file").status_code == 404
    assert coach.get(f"/sets/{set_id}").json()["items"] == []
    assert coach.get(f"/sets/{set_id}/clips/{w.clip.id}").status_code == 404
    assert count(w, Rating, Rating.workspace_id == B) == 1 and count(w, TrainingSetClip) == 1

    assert admin.post(f"/workspaces/{B}/members", data={"user_id": str(w.guest.id)}).status_code == 200
    assert ids(coach.get("/api/frontend/matches")) == [w.match.id]
    assert len(coach.get(f"/api/frontend/clips/{w.clip.id}").json()["ratings"]) == 1
    assert len(coach.get(f"/sets/{set_id}").json()["items"]) == 1


def test_a_clip_of_a_shared_match_goes_into_sets_of_the_viewing_workspace(w, switch):
    coach = client(w, w.guest_coach, B)
    r = coach.post(f"/clips/{w.clip.id}/sets", data={"new_name": "Nasz"})
    if not switch:
        assert r.status_code == 404
        return
    assert r.status_code == 200, r.text
    assert [s["name"] for s in coach.get("/sets").json()["items"]] == ["Nasz"]
    assert client(w, w.home_coach, A).get("/sets").json()["items"] == []
    assert coach.get(f"/sets/{r.json()['id']}/clips/{w.clip.id}/download").status_code == 200


# ---------------------------------------------------------------------------------------------------------------
# What only the home workspace does


def test_the_interface_offers_only_what_the_viewed_workspace_may_do(w, switch):
    admin = client(w, w.boss, A)
    for workspace_id in (A, B):
        away = switch and workspace_id == B
        admin.post("/api/frontend/session/workspace", data={"workspace_id": str(workspace_id)})
        r = admin.get(f"/api/frontend/matches/{w.match.id}")
        if workspace_id == B and not switch:
            # The administrator reaches it from anywhere, as before.
            assert r.status_code == 200 and r.json()["can_edit"] and not r.json()["shared"]
            continue
        match = r.json()
        assert match["shared"] is away
        for key in ("can_edit", "can_delete", "can_upload", "can_describe"):
            assert match[key] is not away, key
        assert match["documents"]["protocol"]["can_manage"] is not away
        video, = match["videos"]
        assert (video["can_edit"], video["can_delete"], video["can_download"]) == (not away,) * 3
        assert (video["sharing"] is None) is away
        assert [c["shareable"] for c in match["clips"]["items"]] == [not away]
        assert match["can_comment"] and match["documents"]["can_start_sheet"]
        clip = admin.get(f"/api/frontend/clips/{w.clip.id}").json()
        assert clip["shared"] is away and clip["can_delete"] is not away and clip["can_rate"] and clip["can_comment"]
        assert (clip["sharing"] is None) is away and (clip["editor"] is None) is away
        assert clip["stream_url"] and clip["set_choices"] is not None
        state = admin.get(f"/api/videos/{w.video.id}/state").json()
        assert state["shared"] is away and state["playable"]
        for key in ("can_mark", "can_clip", "can_download"):
            assert state[key] is not away, key


def test_uploads_and_public_links_are_for_the_home_workspace(w, switch):
    guest = client(w, w.guest, B)
    upload = tus_create(guest, w.match.id, 10)
    link = client(w, w.boss, B).post("/share-links", data={"clip_ids": [str(w.clip.id)],
                                                           "days": str(config.SHARE_DAYS[0])})
    if switch:
        assert upload.status_code == 403 and sharing.HOME_ONLY_MESSAGE in upload.text
        assert link.status_code == 403 and sharing.HOME_ONLY_MESSAGE in link.text
        assert count(w, ShareLink) == 0
    else:
        assert upload.status_code == 400  # as before: there is no such match for them
        assert link.status_code == 201
    assert tus_create(client(w, w.home_ref, A), w.match.id, 10, filename="b.mp4").status_code == 201


def test_a_member_of_both_uploads_and_edits_only_from_the_home_workspace(shared):
    w = shared
    join(w.db, w.home_ref, A, B, roles=("referee",))
    tab = client(w, w.home_ref, B)
    assert tus_create(tab, w.match.id, 10).status_code == 403
    assert tab.get(f"/matches/{w.match.id}/edit").status_code == 403
    tab.post("/api/frontend/session/workspace", data={"workspace_id": str(A)})
    assert tus_create(tab, w.match.id, 10).status_code == 201
    assert tab.get(f"/matches/{w.match.id}/edit").status_code == 200


@pytest.mark.parametrize("enabled", [True, False], ids=["on", "switched off again"])
@pytest.mark.parametrize("kind", ["rating", "comment", "match comment", "set"])
def test_rows_elsewhere_keep_a_referee_of_the_home_workspace_from_deleting(shared, monkeypatch, kind, enabled):
    w = shared
    coach = client(w, w.guest_coach, B)
    url, body = {"rating": (f"/clips/{w.clip.id}/rating", {"verdict": "correct"}),
                 "comment": (f"/clips/{w.clip.id}/comments", {"body": "sekret"}),
                 "match comment": (f"/matches/{w.match.id}/comments", {"body": "sekret"}),
                 "set": (f"/clips/{w.clip.id}/sets", {"new_name": "Sekretny zestaw"})}[kind]
    author = client(w, w.home_ref, A)
    assert author.get(f"/api/frontend/matches/{w.match.id}").json()["can_delete"]
    assert coach.post(url, data=body).status_code in (200, 204)
    monkeypatch.setattr(config, "SHARED_MATCHES", enabled)

    on_clip = kind != "match comment"
    match = author.get(f"/api/frontend/matches/{w.match.id}").json()
    assert not match["can_delete"] and match["videos"][0]["can_delete"] is not on_clip
    assert author.get(f"/api/frontend/clips/{w.clip.id}").json()["can_delete"] is not on_clip
    urls = [f"/matches/{w.match.id}/delete",
            *([f"/videos/{w.video.id}/delete", f"/clips/{w.clip.id}/delete"] if on_clip else [])]
    for url in urls:
        r = author.post(url)
        assert r.status_code == 403, url
        assert not any(word in r.text for word in ("sekret", "Sekret", "RC 2026", "organizacj")), r.text
    assert count(w, Clip, Clip.id == w.clip.id) == 1
    # A coach of the home workspace who made the match may.
    w.match.created_by = w.home_coach.id
    w.db.commit()
    assert client(w, w.home_coach, A).post(f"/matches/{w.match.id}/delete").status_code == 204
    assert count(w, Match, Match.id == w.match.id) == 0
    assert count(w, Rating) == count(w, Comment) == count(w, TrainingSetClip) == 0


def test_a_training_set_of_an_archived_organization_keeps_its_clip(shared):
    """The set loses the clip through the database's cascade, which the row events do not see."""
    w = shared
    assert client(w, w.guest_coach, B).post(f"/clips/{w.clip.id}/sets", data={"new_name": "Ich"}).status_code == 200
    w.db.get(Workspace, B).archived_at = utcnow()
    w.db.commit()
    admin = client(w, w.boss, A)
    match = admin.get(f"/api/frontend/matches/{w.match.id}").json()
    assert match["can_edit"] and not match["can_delete"] and not match["videos"][0]["can_delete"]
    assert not admin.get(f"/api/frontend/clips/{w.clip.id}").json()["can_delete"]
    for url in (f"/matches/{w.match.id}/delete", f"/videos/{w.video.id}/delete", f"/clips/{w.clip.id}/delete"):
        assert admin.post(url).status_code == 403, url
    assert admin.delete(f"/api/clips/{w.clip.id}", params={"confirm": "true"}).status_code == 403
    assert count(w, Clip, Clip.id == w.clip.id) == count(w, TrainingSetClip) == count(w, Video) - 1 == 1


def test_the_sets_of_a_live_organization_stay_editable_when_the_home_is_archived(shared):
    w = shared
    w.db.get(Workspace, A).archived_at = utcnow()
    w.db.commit()
    coach = client(w, w.guest_coach, B)
    assert w.clip.id in ids(coach.get("/api/frontend/clips"))
    assert coach.get(f"/api/frontend/clips/{w.clip.id}").json()["set_choices"] == []
    r = coach.post(f"/clips/{w.clip.id}/sets", data={"new_name": "Nasz"})
    assert r.status_code == 200, r.text
    base = f"/sets/{r.json()['id']}/clips/{w.clip.id}"
    for url, body in ((f"{base}/note", {"note": "x"}), (f"{base}/move", {"direction": "up"}), (f"{base}/remove", {})):
        assert coach.post(url, data=body).status_code == 200, url


def test_a_referee_cannot_undo_a_marker_somebody_elsewhere_commented(shared):
    w = shared
    marker = _clip(w.db, w.video, w.home_ref, 300, described=False)
    coach = client(w, w.guest_coach, B)
    assert coach.post(f"/clips/{marker.id}/comments", data={"body": "x"}).status_code == 204
    author = client(w, w.home_ref, A)
    state = author.get(f"/api/videos/{w.video.id}/state").json()
    assert not next(c for c in state["clips"] if c["id"] == marker.id)["can_delete"]
    assert author.post(f"/api/videos/{w.video.id}/markers/undo").status_code == 403
    assert author.delete(f"/api/clips/{marker.id}", params={"confirm": "true"}).status_code in (403, 404)
    assert count(w, Clip, Clip.id == marker.id) == 1


# ---------------------------------------------------------------------------------------------------------------
# Notifications, digest, watching together, links


def test_notifications_and_digest_follow_the_workspace_of_the_event(shared):
    w, since = shared, utcnow() - timedelta(hours=1)
    assert client(w, w.guest_coach, B).post(f"/clips/{w.clip.id}/rating",
                                            data={"verdict": "correct"}).status_code == 204
    assert client(w, w.home_coach, A).post(f"/clips/{w.clip.id}/comments", data={"body": "z domu"}).status_code == 204
    told = {(n.recipient_id, n.kind, n.context_workspace_id) for n in w.db.scalars(select(Notification))}
    # The crew member of the other organization hears of neither side's events except their own.
    assert told == {(w.guest.id, "rating", B), (w.home_ref.id, "clip_comment", A)}

    guest = client(w, w.guest, B)
    note, = guest.get("/notifications").json()["items"]
    assert guest.post(f"/notifications/{note['id']}/open").json() == {
        "target": f"/clips/{w.clip.id}#oceny", "workspace_id": B}

    until = utcnow() + timedelta(hours=1)
    theirs = repr(digest.collect(w.db, w.guest, None, since, until, "https://x.pl").sections)
    assert f"/clips/{w.clip.id}?organization={B}#oceny" in theirs and "z domu" not in theirs
    # New clips and matches of a group happen in the home workspace, so its coaches alone are told.
    assert digest.collect(w.db, w.guest_coach, None, since, until, "https://x.pl").empty
    assert "klip" in repr(digest.collect(w.db, w.home_coach, None, since, until, "https://x.pl").sections)


def test_with_the_switch_off_links_and_answers_are_as_before(w):
    since = utcnow() - timedelta(hours=1)
    assert client(w, w.home_coach, A).post(f"/clips/{w.clip.id}/comments", data={"body": "x"}).status_code == 204
    ref = client(w, w.home_ref, A)
    note, = ref.get("/notifications").json()["items"]
    assert ref.post(f"/notifications/{note['id']}/open").json() == {"target": f"/clips/{w.clip.id}#komentarze"}
    text = repr(digest.collect(w.db, w.home_ref, None, since, utcnow() + timedelta(hours=1), "https://x.pl").sections)
    assert "organization=" not in text


def test_the_lookup_keeps_the_viewed_workspace_when_the_match_shows_there(w, switch):
    join(w.db, w.guest_coach, A, B, roles=("coach",))
    tab = client(w, w.guest_coach, B)
    for url in (f"/api/frontend/matches/{w.match.id}/workspace", f"/api/frontend/videos/{w.video.id}/workspace",
                f"/api/frontend/clips/{w.clip.id}/workspace"):
        assert tab.get(url).json() == {"workspace_id": B if switch else A}, url
    assert tab.get(f"/api/frontend/matches/{w.other.id}/workspace").json() == {"workspace_id": A}


def test_a_watch_room_belongs_to_its_workspace(shared):
    w = shared
    join(w.db, w.home_coach, A, B, roles=("coach",))
    both = client(w, w.home_coach, B)
    theirs = both.post(f"/api/videos/{w.video.id}/watch").json()["room"]
    both.post("/api/frontend/session/workspace", data={"workspace_id": str(A)})
    ours = both.post(f"/api/videos/{w.video.id}/watch").json()["room"]
    assert theirs != ours
    assert (watch.registry.get(theirs).workspace_id, watch.registry.get(ours).workspace_id) == (B, A)
    for user, workspace_id, room, status in (
            (w.guest_coach, B, theirs, 303), (w.guest_coach, B, ours, 404),
            (w.home_ref, A, ours, 303), (w.home_ref, A, theirs, 404)):
        r = client(w, user, workspace_id).get(f"/watch/{room}", follow_redirects=False)
        assert r.status_code == status, (user.name, room)


def test_the_join_screens_say_what_joining_shows(w, switch):
    admin = client(w, w.boss, B)
    assert ("shares_history" in admin.get(f"/workspaces/{B}").json()) is switch
    token = admin.post(f"/workspaces/{B}/invites").json()["url"].rsplit("/", 1)[-1]
    assert ("shares_history" in client(w, w.home_ref, A).get(f"/join/{token}").json()) is switch


# ---------------------------------------------------------------------------------------------------------------
# Namesakes


@pytest.fixture()
def namesakes(shared):
    """A member of A and a referee of B only share a name; the latter's crew reaches A through a B match."""
    w = shared
    ours = make_user(w.db, [], email="jan@example.com", name="Jan Nowak")
    join(w.db, ours, A, roles=("referee",))
    theirs = make_user(w.db, [], email="jan-b@example.com", name="Jan Nowak")
    join(w.db, theirs, B, roles=("referee",))
    make_match(w.db, officials=(("CC", theirs), ("U1", w.home_ref))).workspace_id = B
    typed = make_match(w.db, officials=(("CC", w.home_ref), ("U1", "Jan Nowak")), created_by=w.home_coach)
    clip = _clip(w.db, make_ready_video(w.db, typed), w.home_ref, 100)
    clip.official_id = typed.official("U1").id
    w.db.commit()
    return SimpleNamespace(w=w, ours=ours, theirs=theirs, match=typed, clip=clip)


def _match_form(match, **officials):
    return {"date": match.date.isoformat(), "level": match.level, **officials}


def test_a_foreign_namesake_does_not_unassign_clips(namesakes):
    n = namesakes
    coach = client(n.w, n.w.home_coach, A)
    form = _match_form(n.match, cc_user=str(n.w.home_ref.id), u1_user=str(n.ours.id))
    assert coach.post(f"/matches/{n.match.id}", data=form).status_code == 200
    n.w.db.expire_all()
    assert n.match.official("U1").user_id == n.ours.id
    assert n.clip.official_id == n.match.official("U1").id
    twice = _match_form(n.match, cc_user=str(n.ours.id), u1_name="Jan Nowak")
    assert coach.post(f"/matches/{n.match.id}", data=twice).status_code == 422


def test_a_foreign_namesake_does_not_take_over_a_typed_name(namesakes):
    n = namesakes
    coach = client(n.w, n.w.home_coach, A)
    listing = coach.get("/api/frontend/matches").json()
    assert sorted(p["value"] for p in listing["people"] if p["label"] == "Jan Nowak") == sorted(
        [f"u{n.ours.id}", f"u{n.theirs.id}"])
    assert ids(coach.get("/api/frontend/matches", params={"person": f"u{n.ours.id}"})) == [n.match.id]


# ---------------------------------------------------------------------------------------------------------------
# Rows of an archived organization


@pytest.mark.parametrize("enabled", [True, False], ids=["on", "off"])
@pytest.mark.parametrize("kind", ["rating", "comment", "sheet"])
def test_a_delete_refused_for_archived_rows_does_not_name_the_reason(shared, monkeypatch, kind, enabled):
    w = shared
    marker = _clip(w.db, w.video, w.home_coach, 300, described=False)
    coach = client(w, w.guest_coach, B)
    clips = [w.clip, marker]
    if kind == "sheet":
        assert coach.post(f"/matches/{w.match.id}/sheets").status_code in (200, 201, 204, 303)
    for clip in clips:
        if kind == "comment":
            assert coach.post(f"/clips/{clip.id}/comments", data={"body": "x"}).status_code == 204
    if kind == "rating":
        assert coach.post(f"/clips/{w.clip.id}/rating", data={"verdict": "correct"}).status_code == 204
        w.db.add(Rating(clip_id=marker.id, coach_id=w.guest_coach.id, verdict="correct", workspace_id=B))
    w.db.get(Workspace, B).archived_at = utcnow()
    w.db.commit()
    monkeypatch.setattr(config, "SHARED_MATCHES", enabled)
    home = client(w, w.home_coach, A)
    w.match.created_by = w.clip.author_id = w.home_coach.id
    w.db.commit()

    requests = [("POST", f"/matches/{w.match.id}/delete")]
    if kind != "sheet":
        requests += [("POST", f"/videos/{w.video.id}/delete"), ("POST", f"/clips/{w.clip.id}/delete"),
                     ("DELETE", f"/api/clips/{marker.id}"), ("POST", f"/api/videos/{w.video.id}/markers/undo")]
    for method, url in requests:
        r = home.request(method, url)
        assert r.status_code == 403, (url, r.status_code, r.text)
        assert r.json()["detail"] == archive.FrozenRowsError().detail, (url, r.text)
    assert count(w, Clip, Clip.id.in_([c.id for c in clips])) == 2


@pytest.mark.parametrize("enabled", [True, False], ids=["on", "off"])
def test_the_recording_state_asks_about_foreign_rows_once(w, monkeypatch, enabled):
    monkeypatch.setattr(config, "SHARED_MATCHES", enabled)
    for second in range(300, 306):
        _clip(w.db, w.video, w.home_ref, second, described=False)
    author = client(w, w.home_ref, A)
    asked = []

    def listen(conn, cursor, statement, *args):
        if "training_set_clips" in statement and "ratings" in statement:
            asked.append(statement)

    engine = w.db.get_bind()
    event.listen(engine, "before_cursor_execute", listen)
    try:
        state = author.get(f"/api/videos/{w.video.id}/state").json()
    finally:
        event.remove(engine, "before_cursor_execute", listen)
    assert len(state["clips"]) == 7 and all(c["can_delete"] for c in state["clips"] if c["mine"])
    assert 1 <= len(asked) <= 2, len(asked)


# ---------------------------------------------------------------------------------------------------------------
# Digest headings


def test_digest_headings_name_the_organization_and_split_by_it(shared):
    w, since, until = shared, utcnow() - timedelta(hours=1), utcnow() + timedelta(hours=1)
    assert client(w, w.guest_coach, B).post(f"/clips/{w.clip.id}/rating",
                                            data={"verdict": "correct"}).status_code == 204
    url = f"https://x.pl/matches/{w.match.id}"
    section, = digest.collect(w.db, w.guest, None, since, until, "https://x.pl").sections
    assert section.url == f"{url}?organization={B}"
    assert {entry.url for entry in section.entries} == {section.url}

    join(w.db, w.guest, A, B, roles=("referee",))
    assert client(w, w.home_coach, A).post(f"/clips/{w.clip.id}/comments", data={"body": "x"}).status_code == 204
    sections = digest.collect(w.db, w.guest, None, since, until, "https://x.pl").sections
    assert [s.url for s in sections] == [f"{url}?organization={A}", f"{url}?organization={B}"]
    assert len({s.title for s in sections}) == 2
    for section in sections:
        assert {entry.url for entry in section.entries} == {section.url}


# ---------------------------------------------------------------------------------------------------------------
# Delete warning and crew links


def _crew_links(w, found) -> dict[str, int]:
    """Crew names the screen links to a profile, with the status that profile answers."""
    match = found.get(f"/api/frontend/matches/{w.match.id}").json()
    return {o["name"]: found.get(f"/referees/{o['user_id']}").status_code
            for o in match["officials"] if o["user_id"] and o.get("profile", True)}


def test_a_shared_match_links_only_crew_profiles_that_open(shared):
    w = shared
    assert _crew_links(w, client(w, w.home_coach, A)) == {"Sędzia Domowy": 200}
    assert _crew_links(w, client(w, w.guest_coach, B)) == {"Sędzia Gość": 200}


def test_deleting_a_shared_match_is_announced_whether_or_not_others_wrote_on_it(w, switch):
    home = client(w, w.home_coach, A)
    detail = home.get(f"/api/frontend/matches/{w.match.id}").json()
    assert detail.get("seen_elsewhere", False) is switch
    assert "seen_elsewhere" not in home.get(f"/api/frontend/matches/{w.other.id}").json()
    if not switch:
        assert all("profile" not in o for o in detail["officials"])
