"""Collections by workspace: lists, pickers, aggregates, cross-references, notifications, digest and creation.

Two workspaces hold the same kinds of content (`build_world` of the isolation test). `dual` is an active member of
both, so nothing here is hidden by a missing access right: whatever stays out of a list is left out by the list.
"""
from __future__ import annotations

import io
import zipfile
from datetime import timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, select

from app import config, digest, feedback, notify, referee_profile, self_assessment_pdf, watch
from app.models import (DEFAULT_WORKSPACE_ID, AuthSession, Clip, GroupMember, Match, MatchOfficial, Notification,
                        SelfAssessment, ShareLinkClip, SheetRow, Tag, TrainingGroup, TrainingSet, TrainingSetClip,
                        TrainingSetGroup, UploadSession, User, Workspace, WorkspaceMember)
from app.timeutil import utcnow
from app.workspaces import NO_WORKSPACE_MESSAGE
from tests.helpers import TUS, category_named, give_roles, join, make_user, tus_metadata
from tests.test_workspace_isolation import MISSING, OTHER_WORKSPACE_ID, ROUTES, Caller, build_world

A, B = DEFAULT_WORKSPACE_ID, OTHER_WORKSPACE_ID


def select_workspace(db, user, workspace_id: int | None) -> None:
    for session in db.scalars(select(AuthSession).where(AuthSession.user_id == user.id)):
        session.workspace_id = workspace_id
    db.commit()


def add_to_world(db, world, user, function="U2") -> None:
    """Gives the account something of its own in the workspace: the match and a crew slot in it, both kinds of
    group membership and a self-assessment.
    """
    ids = world.ids
    db.get(Match, ids["match"]).created_by = user.id
    db.add(MatchOfficial(match_id=ids["match"], function=function, user_id=user.id))
    db.add(GroupMember(group_id=ids["group"], user_id=user.id, role="coach"))
    db.add(GroupMember(group_id=ids["spare_group"], user_id=user.id, role="referee"))
    own = SelfAssessment(user_id=user.id, workspace_id=world.workspace_id)
    db.add(own)
    db.commit()
    ids["dual_assessment"] = own.id


@pytest.fixture()
def w(db, monkeypatch):
    monkeypatch.setattr(self_assessment_pdf, "render_pdf", lambda sa: b"%PDF-1.4")
    watch.registry.rooms.clear()
    db.add(Workspace(id=B, name="RC 2026/27", self_assessment_form=True))
    db.commit()
    a = build_world(db, A, "a")
    b = build_world(db, B, "b")
    dual = make_user(db, ["coach", "referee"], email="dual@example.com", name="Dwoje Dwa")
    join(db, dual, A, B)
    for world in (a, b):
        add_to_world(db, world, dual)
    admin = make_user(db, ["admin"], email="boss@example.com", name="Boss Bez")
    join(db, admin)
    db.expire_all()
    caller = Caller(db, dual)
    yield SimpleNamespace(db=db, a=a, b=b, dual=dual, admin=admin, caller=caller, client=caller.main)
    watch.registry.rooms.clear()


def show(w, world) -> None:
    select_workspace(w.db, w.dual, world.workspace_id)


def dictionary_manager(w, world):
    """A client of the global administrator looking at `world`; the dictionaries are theirs alone."""
    client = Caller(w.db, w.admin).main

    def look_at(other) -> None:
        select_workspace(w.db, w.admin, other.workspace_id)

    look_at(world)
    return client, look_at


def get(client, url, **params) -> dict:
    r = client.get(url, params=params)
    assert r.status_code == 200, f"{url}: {r.status_code} {r.text[:300]}"
    return r.json()


def values(options) -> set[str]:
    return {o["value"] for o in options}


def ids_of(items) -> set:
    return {item["id"] for item in items}


def user_named(db, world, key: str) -> User:
    return db.get(User, world.ids[key])


# ---------------------------------------------------------------------------------------------------------------
# Lists and filter options: each one as `(client, world)` -> what it shows, and what it has to show

def match_items(client, world):
    return ids_of(get(client, "/api/frontend/matches")["items"])


def match_people_options(client, world):
    return values(get(client, "/api/frontend/matches")["people"])


def match_group_options(client, world):
    return values(get(client, "/api/frontend/matches")["groups"])


def match_levels(client, world):
    return set(get(client, "/api/frontend/matches")["levels"]) - {"II liga"}


def clip_items(client, world):
    return ids_of(get(client, "/api/frontend/clips")["items"])


def clip_match_options(client, world):
    return values(get(client, "/api/frontend/clips")["options"]["match_id"])


def clip_person_options(client, world):
    return values(get(client, "/api/frontend/clips")["options"]["person"]) - {"team"}


def clip_group_options(client, world):
    return values(get(client, "/api/frontend/clips")["options"]["group"])


def submitted_assessments(client, world):
    return ids_of(get(client, "/self-assessments")["submitted"])


def own_assessments(client, world):
    return ids_of(get(client, "/self-assessments")["mine"])


def set_items(client, world):
    return ids_of(get(client, "/sets")["items"])


def group_items(client, world):
    return ids_of(get(client, "/groups")["items"])


def current_members(client, world):
    """The members page of the workspace the session has selected."""
    selected = get(client, "/api/frontend/session")["user"]["workspace"]
    if selected is None:
        return set()
    return {f"u{item['id']}" for item in get(client, f"/workspaces/{selected['id']}")["items"]}


def crew(world, dual_id):
    return {f"u{world.ids['owner']}", f"u{world.ids['mate']}", f"u{dual_id}"}


def clips_of(w, world):
    return set(w.db.scalars(select(Clip.id).join(Match).where(Match.workspace_id == world.workspace_id)))


def group_ids(w, world):
    return {world.ids["group"], world.ids["spare_group"]}


LISTS = {
    "matches": (match_items, lambda w, x: {x.ids["match"]}),
    "match list people": (match_people_options, lambda w, x: crew(x, w.dual.id)),
    "match list groups": (match_group_options, lambda w, x: {str(i) for i in group_ids(w, x)}),
    "match list legacy levels": (match_levels, lambda w, x: {f"Stara liga {x.workspace_id}"}),
    "clips": (clip_items, clips_of),
    "clip list matches": (clip_match_options, lambda w, x: {str(x.ids["match"])}),
    "clip list people": (clip_person_options, lambda w, x: crew(x, w.dual.id)),
    "clip list groups": (clip_group_options, lambda w, x: {str(i) for i in group_ids(w, x)}),
    "submitted self-assessments": (submitted_assessments, lambda w, x: {x.ids["submitted_assessment"]}),
    "own self-assessments": (own_assessments, lambda w, x: {x.ids["dual_assessment"]}),
    "training sets": (set_items, lambda w, x: {x.ids["set"], x.ids["spare_set"]}),
    "groups": (group_items, group_ids),
    "members": (current_members, lambda w, x: {f"u{x.ids[key]}" for key in ("owner", "mate", "colleague", "newcomer")}
                | {f"u{w.dual.id}"}),
}


def _legacy_levels(w):
    for world in (w.a, w.b):
        match = w.db.get(Match, world.ids["match"])
        match.level = f"Stara liga {world.workspace_id}"
    w.db.commit()


@pytest.mark.parametrize("name", LISTS)
def test_a_list_shows_the_current_workspace_only(w, name):
    _legacy_levels(w)
    fetch, expected = LISTS[name]
    for world in (w.a, w.b, w.a):
        show(w, world)
        assert fetch(w.client, world) == expected(w, world), world.workspace_id


@pytest.mark.parametrize("name", [n for n in LISTS if n != "own self-assessments"])
def test_an_administrator_sees_one_workspace_too(w, name):
    _legacy_levels(w)
    fetch, expected = LISTS[name]
    client = Caller(w.db, w.admin).main
    for world, selected in ((w.a, None), (w.b, B)):  # no membership: the default workspace, or any selected one
        select_workspace(w.db, w.admin, selected)
        assert fetch(client, world) == expected(w, world), world.workspace_id


@pytest.mark.parametrize("name", LISTS)
def test_without_a_membership_every_list_is_empty(w, name):
    _legacy_levels(w)
    fetch, expected = LISTS[name]
    show(w, w.a)
    assert fetch(w.client, w.a) == expected(w, w.a)
    join(w.db, w.dual)
    assert fetch(w.client, w.a) == set()


def test_the_current_workspace_needs_an_active_membership(w):
    join(w.db, w.dual, A, B)
    select_workspace(w.db, w.dual, None)
    assert match_items(w.client, w.a) == {w.a.ids["match"]}, "nothing selected: the first membership"
    select_workspace(w.db, w.dual, B)
    assert match_items(w.client, w.b) == {w.b.ids["match"]}
    membership = w.db.get(WorkspaceMember, (B, w.dual.id))
    membership.status = "pending"
    w.db.commit()
    assert match_items(w.client, w.a) == {w.a.ids["match"]}, "a selection that lapsed is ignored"


@pytest.mark.parametrize(("param", "value"), [
    ("match_id", lambda x: x.ids["match"]), ("group", lambda x: x.ids["group"]),
    ("person", lambda x: f"u{x.ids['owner']}"), ("video_id", lambda x: x.ids["video"]),
])
def test_a_clip_filter_cannot_reach_the_other_workspace(w, param, value):
    show(w, w.a)
    assert get(w.client, "/api/frontend/clips", **{param: value(w.a)})["items"]
    assert get(w.client, "/api/frontend/clips", **{param: value(w.b)})["items"] == []


@pytest.mark.parametrize(("param", "value"), [
    ("group", lambda x: x.ids["spare_group"]), ("person", lambda x: f"u{x.ids['mate']}"),
])
def test_a_match_filter_cannot_reach_the_other_workspace(w, param, value):
    w.db.add(GroupMember(group_id=w.a.ids["spare_group"], user_id=w.a.ids["mate"], role="referee"))
    w.db.add(GroupMember(group_id=w.b.ids["spare_group"], user_id=w.b.ids["mate"], role="referee"))
    w.db.commit()
    show(w, w.a)
    assert get(w.client, "/api/frontend/matches", **{param: value(w.a)})["items"]
    assert get(w.client, "/api/frontend/matches", **{param: value(w.b)})["items"] == []


def _exported(caller, **params) -> int:
    r = caller.v2.get("/clips/export.zip", params=params)
    if r.status_code == 404:
        return 0
    with zipfile.ZipFile(io.BytesIO(r.content)) as archive:
        return len([n for n in archive.namelist() if n.endswith(".mp4")])


def test_the_export_holds_the_current_workspace_only(w):
    for world, other in ((w.a, w.b), (w.b, w.a)):
        show(w, world)
        assert _exported(w.caller) == 2
        assert _exported(w.caller, ids=[world.ids["clip"], other.ids["clip"]]) == 1
        assert _exported(w.caller, ids=[other.ids["clip"]]) == 0


# ---------------------------------------------------------------------------------------------------------------
# People pickers and accounts chosen by id

def _match_referees(client, world):
    return values(get(client, "/matches/new")["referees"])


def _edit_referees(client, world):
    return values(get(client, f"/matches/{world.ids['match']}/edit")["referees"])


def _new_clip_referees(client, world):
    return values(get(client, "/clips/new")["referees"])


def _describe_referees(client, world):
    data = get(client, f"/api/frontend/clips/{world.ids['standalone_clip']}")
    return values(data["editor"]["header"]["referees"])


def referees_of(w, world):
    return {str(i) for i in (world.ids["owner"], world.ids["mate"], world.ids["newcomer"], w.dual.id)}


PICKERS = {"new match": _match_referees, "edited match": _edit_referees, "new clip": _new_clip_referees,
           "clip without a match": _describe_referees}


@pytest.mark.parametrize("name", PICKERS)
def test_a_referee_picker_offers_members_only(w, name):
    for world in (w.a, w.b):
        show(w, world)
        assert PICKERS[name](w.client, world) == referees_of(w, world)


def test_group_candidates_are_members_of_the_groups_workspace(w):
    client = Caller(w.db, w.admin).main  # the group decides, not the current workspace
    for world in (w.a, w.b):
        candidates = get(client, f"/groups/{world.ids['spare_group']}")["candidates"]
        assert values(candidates["coach"]) == {str(world.ids[k]) for k in ("owner", "colleague", "newcomer")}
        assert values(candidates["referee"]) == {str(world.ids[k]) for k in ("owner", "mate", "newcomer")}


@pytest.mark.parametrize("role", ["referees", "coaches"])
def test_a_group_accepts_members_only(w, role):
    url = f"/groups/{w.a.ids['group']}/{role}"
    foreign = w.client.post(url, data={"user_id": str(w.b.ids["newcomer"])})
    absent = w.client.post(url, data={"user_id": str(MISSING)})
    assert (foreign.status_code, foreign.json()) == (absent.status_code, absent.json()) and foreign.status_code == 422
    assert w.client.post(url, data={"user_id": str(w.a.ids["newcomer"])}).status_code == 200


def _match_form(cc: int, **more) -> dict:
    return {"date": "2026-10-28", "level": "II liga", "cc_user": str(cc), "u1_name": "Ktoś Inny", **more}


def test_a_crew_takes_members_only(w):
    show(w, w.a)
    for url in ("/matches", f"/matches/{w.a.ids['match']}"):
        assert w.client.post(url, data=_match_form(w.b.ids["owner"])).status_code == 422, url
        assert w.client.post(url, data=_match_form(w.a.ids["owner"])).status_code in (200, 201), url


def _standalone_upload(client, referee: int, category: int, filename="s.mp4"):
    return client.post("/uploads/", headers={**TUS, "Upload-Length": "10", "Upload-Metadata": tus_metadata(
        filename=filename, standalone="1", league="II liga", function="CC", referee_user=referee,
        category_id=category)})


def test_a_new_clip_takes_a_referee_of_the_current_workspace(w):
    show(w, w.a)
    kroki = category_named(w.db, "kroki")
    assert _standalone_upload(w.client, w.b.ids["mate"], kroki).status_code == 422
    assert _standalone_upload(w.client, w.a.ids["mate"], kroki).status_code == 201


def _clip_form(w, referee: int) -> dict:
    return {"league": "II liga", "function": "CC", "referee_user": str(referee), "description": "x",
            "category_id": str(category_named(w.db, "kroki"))}


def test_an_edited_clip_takes_a_referee_of_its_own_workspace(w):
    show(w, w.a)
    url = f"/clips/{w.b.ids['standalone_clip']}/update"
    assert w.client.post(url, data=_clip_form(w, w.a.ids["mate"])).status_code == 422
    assert w.client.post(url, data=_clip_form(w, w.b.ids["mate"])).status_code == 204


def test_a_former_member_stays_in_the_crew_but_is_not_offered_anew(w):
    show(w, w.a)
    mate = user_named(w.db, w.a, "mate")
    join(w.db, mate, B)
    edit = get(w.client, f"/matches/{w.a.ids['match']}/edit")
    assert str(mate.id) in values(edit["referees"]) and edit["values"]["u1_user"] == str(mate.id)
    assert str(mate.id) not in _match_referees(w.client, w.a)
    assert w.client.post(f"/matches/{w.a.ids['match']}", data=edit["values"]).status_code == 200
    w.db.expire_all()
    assert w.db.get(Match, w.a.ids["match"]).official("U1").user_id == mate.id
    assert w.client.post("/matches", data=_match_form(mate.id)).status_code == 422
    assert f"u{mate.id}" in match_people_options(w.client, w.a), "their past matches stay findable"


def test_a_former_member_stays_the_referee_of_a_clip(w):
    show(w, w.a)
    mate = user_named(w.db, w.a, "mate")
    url = f"/clips/{w.a.ids['standalone_clip']}/update"
    assert w.client.post(url, data=_clip_form(w, mate.id)).status_code == 204
    join(w.db, mate, B)
    header = get(w.client, f"/api/frontend/clips/{w.a.ids['standalone_clip']}")["editor"]["header"]
    assert str(mate.id) in values(header["referees"])
    assert w.client.post(url, data=_clip_form(w, mate.id)).status_code == 204
    w.db.expire_all()
    assert w.db.get(Clip, w.a.ids["standalone_clip"]).official.user_id == mate.id


def test_editing_a_group_keeps_a_former_member(w):
    mate = user_named(w.db, w.a, "mate")
    join(w.db, mate, B)
    group = w.a.ids["group"]
    assert w.client.post(f"/groups/{group}/edit", data={"name": "Nowa"}).status_code == 200
    assert mate.id in {row["id"] for row in get(w.client, f"/groups/{group}")["activity"]}


# ---------------------------------------------------------------------------------------------------------------
# Aggregates

def test_a_referee_profile_belongs_to_the_current_workspace(w):
    for world, other in ((w.a, w.b), (w.b, w.a)):
        show(w, world)
        assert w.client.get(f"/referees/{other.ids['mate']}").status_code == 404
        profile = get(w.client, f"/referees/{world.ids['mate']}", range="all")
        assert ids_of(profile["matches"]) == {world.ids["match"]}
        assert ids_of(profile["groups"]) == {world.ids["group"]}
        assert ids_of(get(w.client, f"/referees/{w.dual.id}", range="all")["matches"]) == {world.ids["match"]}


def test_a_profile_counts_clips_of_the_current_workspace_only(w):
    for world in (w.a, w.b):
        show(w, world)
        profile = get(w.client, f"/referees/{world.ids['owner']}", range="all")
        assert ids_of(profile["clips"]) == clips_of(w, world)
        assert profile["total"]["clips"] == 3
        assert {r["clip_id"] for r in profile["ratings"]} == {world.ids["clip"]}
        assert {c["clip_id"] for c in profile["comments"]} == {world.ids["clip"]}


def test_ones_own_profile_opens_without_a_membership_and_is_empty(w):
    client = Caller(w.db, w.dual).main
    assert get(client, f"/referees/{w.dual.id}", range="all")["matches"]
    join(w.db, w.dual)
    assert get(client, f"/referees/{w.dual.id}", range="all")["matches"] == []
    assert client.get(f"/referees/{w.a.ids['mate']}").status_code == 404


def test_group_activity_counts_the_groups_workspace_only(w):
    both = user_named(w.db, w.b, "owner")
    w.db.execute(delete(GroupMember).where(GroupMember.user_id == both.id))
    w.db.add_all(GroupMember(group_id=x.ids["group"], user_id=both.id, role="referee") for x in (w.a, w.b))
    join(w.db, both, A, B)

    def markers(world):
        rows = get(w.client, f"/groups/{world.ids['group']}")["activity"]
        return next(row["markers"] for row in rows if row["id"] == both.id)

    assert (markers(w.a), markers(w.b)) == (0, 3), "all their clips are in the second workspace"


def test_the_review_queue_holds_the_groups_workspace_only(w):
    client = Caller(w.db, w.admin).main
    for world in (w.a, w.b):  # dual is a referee of the spare group and sits in both crews
        queue = get(client, f"/groups/{world.ids['spare_group']}/review")["items"]
        assert ids_of(queue) == {world.ids["clip"]}


def test_dictionary_counts_show_the_current_workspace(w):
    db = w.db
    tag = Tag(code="DW", name="Dwa")
    db.add(tag)
    db.commit()
    db.get(Clip, w.b.ids["clip"]).tags.append(tag)
    db.commit()
    element = db.scalars(select(SheetRow.element_id).limit(1)).one()
    client, look_at = dictionary_manager(w, w.a)

    def row(url, key, value):
        return next(item for item in get(client, url)["items"] if item[key] == value)

    tagged = row("/admin/tags", "id", tag.id)
    assert (tagged["used"], tagged["used_elsewhere"]) == (0, True)
    for url, key, value in (("/admin/categories", "name", "kroki"), ("/admin/leagues", "name", "II liga"),
                            ("/admin/sheet-elements", "id", element)):
        here = row(url, key, value)
        look_at(w.b)
        there = row(url, key, value)
        look_at(w.a)
        assert here["used"] == there["used"] > 0, url  # both worlds are built alike
        assert here["used_elsewhere"] and there["used_elsewhere"], url
    look_at(w.b)
    tagged = row("/admin/tags", "id", tag.id)
    assert (tagged["used"], tagged["used_elsewhere"]) == (1, False)


@pytest.mark.parametrize(("url", "lookup"), [
    ("/admin/categories", ("name", "kroki")), ("/admin/leagues", ("name", "II liga")),
])
def test_a_dictionary_entry_used_elsewhere_cannot_be_deleted(w, url, lookup):
    """The guard counts everywhere, and its message gives away no number of another workspace."""
    key, value = lookup
    client, _ = dictionary_manager(w, w.a)
    entry = next(item for item in get(client, url)["items"] if item[key] == value)
    r = client.post(f"{url}/{entry['id']}/delete")
    assert r.status_code == 409 and "w innej organizacji" in r.json()["detail"], r.text
    assert not any(ch.isdigit() for ch in r.json()["detail"])


def test_deleting_a_tag_does_not_give_away_the_count_of_another_workspace(w):
    tag = Tag(code="DW", name="Dwa")
    w.db.add(tag)
    w.db.commit()
    w.db.get(Clip, w.b.ids["clip"]).tags.append(tag)
    w.db.commit()
    client, _ = dictionary_manager(w, w.a)
    notice = client.post(f"/admin/tags/{tag.id}/delete").json()["notice"]
    assert "zdjęty z klipów: 0" in notice and "w innych organizacjach" in notice


# ---------------------------------------------------------------------------------------------------------------
# Cross-references

def test_a_clip_goes_only_into_a_set_of_its_workspace(w):
    url = f"/clips/{w.a.ids['clip']}/sets"
    assert w.client.post(url, data={"set_id": str(w.b.ids["spare_set"])}).status_code == 422
    assert w.client.post(url, data={"set_id": str(w.a.ids["spare_set"])}).status_code == 200
    show(w, w.b)  # the clip decides, not the current workspace
    for world in (w.a, w.b):
        choices = get(w.client, f"/api/frontend/clips/{world.ids['clip']}")["set_choices"]
        assert ids_of(choices) == {world.ids["set"], world.ids["spare_set"]}


def test_a_set_is_pinned_only_to_a_group_of_its_workspace(w):
    url = f"/sets/{w.a.ids['set']}/groups"
    assert w.client.post(url, data={"group_id": str(w.b.ids["spare_group"])}).status_code == 422
    show(w, w.b)
    detail = get(w.client, f"/sets/{w.a.ids['set']}")
    assert values(detail["group_choices"]) == {str(w.a.ids["spare_group"])}
    assert w.client.post(url, data={"group_id": str(w.a.ids["spare_group"])}).status_code == 200


def test_links_that_already_cross_workspaces_are_not_shown(w):
    """Rows like these could be made before the checks; a member of both must not see them either."""
    db, mine, theirs = w.db, w.a.ids, w.b.ids
    db.add_all([TrainingSetClip(set_id=mine["set"], clip_id=theirs["clip"], position=2),
                TrainingSetGroup(set_id=mine["set"], group_id=theirs["spare_group"]),
                TrainingSetGroup(set_id=theirs["set"], group_id=mine["spare_group"])])
    db.commit()
    show(w, w.a)
    admin = Caller(db, w.admin).main
    detail = get(w.client, f"/sets/{mine['set']}")
    assert ids_of(detail["items"]) == {mine["clip"]} and ids_of(detail["groups"]) == {mine["group"]}
    listed = next(item for item in get(w.client, "/sets")["items"] if item["id"] == mine["set"])
    assert listed["clips"] == 1 and ids_of(listed["groups"]) == {mine["group"]}
    assert get(admin, f"/groups/{mine['spare_group']}")["pinned"] == []
    assert ids_of(get(w.client, f"/groups/{mine['group']}")["pinned"]) == {mine["set"]}
    for suffix in ("", "/download"):
        assert w.client.get(f"/sets/{mine['set']}/clips/{theirs['clip']}{suffix}").status_code == 404
        assert w.client.get(f"/sets/{mine['set']}/clips/{mine['clip']}{suffix}").status_code == 200


def test_a_self_assessment_takes_clips_of_its_own_match_only(w):
    url = f"/self-assessments/{w.a.ids['dual_assessment']}/edit"
    w.db.get(SelfAssessment, w.a.ids["dual_assessment"]).match_id = w.a.ids["match"]
    w.db.commit()
    assert w.client.post(url, data={"action": f"add:{w.b.ids['clip']}"}).status_code == 422
    assert w.client.post(url, data={"action": f"add:{w.a.ids['clip']}"}).status_code == 200


def test_a_share_link_holds_clips_of_one_workspace(w):
    days = str(config.SHARE_DAYS[0])

    def create(*clips):
        return w.client.post("/share-links", data={"clip_ids": [str(c) for c in clips], "days": days})

    before = len(w.db.scalars(select(ShareLinkClip)).all())
    r = create(w.a.ids["clip"], w.b.ids["clip"])
    assert r.status_code == 422 and "z jednej organizacji" in r.json()["detail"]
    assert len(w.db.scalars(select(ShareLinkClip)).all()) == before
    assert create(w.a.ids["clip"], w.a.ids["standalone_clip"]).status_code == 201
    assert create(w.b.ids["clip"]).status_code == 201


# ---------------------------------------------------------------------------------------------------------------
# Notifications

def _recipients(db, **where) -> set[int]:
    return set(db.scalars(select(Notification.recipient_id).filter_by(**where)))


def test_only_members_are_notified(w):
    db = w.db
    db.execute(delete(Notification))
    mate = user_named(db, w.a, "mate")
    join(db, mate, B)  # still in the crew of the match
    feedback.create_comment(db, w.dual.id, "x", match_id=w.a.ids["match"],
                            workspace_id=db.get(Match, w.a.ids["match"]).workspace_id)
    db.commit()
    assert _recipients(db, match_id=w.a.ids["match"]) == {w.a.ids["owner"]}


def test_a_new_group_member_is_told(w):
    db = w.db
    db.execute(delete(Notification))
    db.commit()
    assert w.client.post(f"/groups/{w.b.ids['group']}/coaches",
                         data={"user_id": str(w.b.ids["newcomer"])}).status_code == 200
    assert _recipients(db, group_id=w.b.ids["group"]) == {w.b.ids["newcomer"]}


def _submitted(db, sa):
    sa.status, sa.submitted_at = "submitted", utcnow()
    db.commit()
    return sa


def test_a_self_assessment_tells_the_coaches_of_its_workspace(w):
    db = w.db
    db.execute(delete(Notification))
    db.execute(delete(GroupMember).where(GroupMember.user_id == w.dual.id))
    db.add_all(GroupMember(group_id=x.ids["group"], user_id=w.dual.id, role="referee") for x in (w.a, w.b))
    join(db, user_named(db, w.a, "colleague"), B)  # still a coach of the group, no longer a member
    join(db, user_named(db, w.b, "owner"), A, B)  # a member, but coaches the referee in the other workspace only
    sa = _submitted(db, db.get(SelfAssessment, w.a.ids["dual_assessment"]))
    notify.self_assessment_submitted(db, sa)
    db.commit()
    assert _recipients(db, self_assessment_id=sa.id) == {w.a.ids["owner"]}


def _notify(w) -> dict[int, set[int]]:
    """One notification of every kind of target for `dual` in each workspace, returned as ids per workspace."""
    db = w.db
    db.execute(delete(Notification))
    made = {}
    for world in (w.a, w.b):
        loose = _submitted(db, db.get(SelfAssessment, world.ids["loose_assessment"]))
        notes = [Notification(recipient_id=w.dual.id, kind="match_comment", match_id=world.ids["match"]),
                 Notification(recipient_id=w.dual.id, kind="group_added", group_id=world.ids["group"]),
                 Notification(recipient_id=w.dual.id, kind="self_assessment", self_assessment_id=loose.id)]
        for note in notes:
            note.context_workspace_id = world.workspace_id
        db.add_all(notes)
        db.commit()
        made[world.workspace_id] = {n.id for n in notes}
    return made


def test_notifications_follow_the_memberships_not_the_current_workspace(w):
    made = _notify(w)

    def listed():
        data = get(w.client, "/notifications")
        assert get(w.client, "/notifications/bell")["unread"] == data["unread"]
        return ids_of(data["items"]), data["unread"]

    show(w, w.a)
    assert listed() == (made[A] | made[B], 6)
    join(w.db, w.dual, A)
    assert listed() == (made[A], 3)
    assert w.client.post("/notifications/read-all").status_code == 204
    assert listed() == (made[A], 0)
    join(w.db, w.dual, A, B)
    assert listed() == (made[A] | made[B], 3), "read-all did not touch what was hidden"


def test_the_digest_leaves_out_workspaces_the_user_left(w):
    _notify(w)
    db, since, until = w.db, utcnow() - timedelta(days=1), utcnow() + timedelta(minutes=1)

    def mentioned() -> str:
        found = digest.collect(db, w.dual, None, since, until, "https://x.pl")
        return " ".join([*(s.title for s in found.sections),
                         *(f"{e.text} {e.url}" for s in found.sections for e in s.entries)])

    def has(world, text) -> list[bool]:
        ids = world.ids
        return [f"/matches/{ids['match']}" in text, f"grupy G {'a' if world is w.a else 'b'}" in text,
                f"/self-assessments/{ids['loose_assessment']}" in text]

    text = mentioned()
    assert has(w.a, text) == has(w.b, text) == [True, True, True]
    join(db, w.dual, A)
    text = mentioned()
    assert has(w.a, text) == [True, True, True] and has(w.b, text) == [False, False, False]


@pytest.mark.parametrize("news", ["described clips", "a new match"])
def test_the_digest_takes_new_content_from_the_coached_groups_workspaces(w, news):
    db, since, until = w.db, utcnow() - timedelta(days=1), utcnow() + timedelta(minutes=1)
    db.execute(delete(Notification))
    for clip in db.scalars(select(Clip).where(Clip.described_at.is_not(None))):
        clip.described_at = utcnow() if news == "described clips" else since - timedelta(days=1)
    for world in (w.a, w.b):  # someone else's match, so it counts as news
        match = db.get(Match, world.ids["match"])
        match.created_by = world.ids["owner"]
        match.created_at = utcnow() if news == "a new match" else since - timedelta(days=1)
    db.commit()

    def matches() -> set[int]:
        found = digest.collect(db, w.dual, None, since, until, "https://x.pl")
        return {int(s.url.rsplit("/", 1)[-1]) for s in found.sections if "/matches/" in (s.url or "")}

    # dual coaches the groups "G", whose referee is the mate of the same workspace.
    assert matches() == {w.a.ids["match"], w.b.ids["match"]}
    join(db, w.dual, A)
    assert matches() == {w.a.ids["match"]}
    # A referee of a coached group who also works elsewhere does not bring that work along.
    join(db, w.dual, A, B)
    db.execute(delete(GroupMember).where(GroupMember.group_id == w.b.ids["group"],
                                         GroupMember.user_id == w.b.ids["mate"]))
    db.get(Match, w.b.ids["match"]).official("CC").user_id = w.a.ids["mate"]
    db.commit()
    assert matches() == {w.a.ids["match"]}


# ---------------------------------------------------------------------------------------------------------------
# Creation

CREATE = {
    "match": (Match, lambda w, c: c.post("/matches", data=_match_form(w.dual.id))),
    "group": (TrainingGroup, lambda w, c: c.post("/groups", data={"name": "Nowa"})),
    "training set": (TrainingSet, lambda w, c: c.post("/sets", data={"name": "Nowy"})),
    "self-assessment": (SelfAssessment, lambda w, c: c.post("/self-assessments/new")),
    "clip upload": (UploadSession, lambda w, c: _standalone_upload(c, w.dual.id, category_named(w.db, "kroki"))),
}


def _new_row(w, model, client, call):
    before = set(w.db.scalars(select(model.id)))
    r = call(w, client)
    assert r.status_code in (200, 201), r.text
    (made,) = set(w.db.scalars(select(model.id))) - before
    w.db.expire_all()
    return w.db.get(model, made)


@pytest.mark.parametrize("name", CREATE)
def test_new_content_without_a_parent_takes_the_current_workspace(w, name):
    model, call = CREATE[name]
    w.db.execute(delete(UploadSession))
    w.db.commit()
    for world in (w.b, w.a):
        show(w, world)
        row = _new_row(w, model, w.client, call)
        assert row.workspace_id == world.workspace_id
        if model is UploadSession:
            w.db.delete(row)
            w.db.commit()


def test_content_made_from_a_parent_keeps_the_parents_workspace(w):
    show(w, w.a)
    made = w.client.post(f"/clips/{w.b.ids['clip']}/sets", data={"new_name": "Z klipu"}).json()["id"]
    assert w.db.get(TrainingSet, made).workspace_id == B
    # Not a self-assessment: that one is written where the tab looks, so the match's workspace has to be selected.
    assert w.client.post(f"/matches/{w.b.ids['match']}/self-assessments").status_code == 409
    show(w, w.b)
    made = w.client.post(f"/matches/{w.b.ids['match']}/self-assessments").json()["id"]
    assert w.db.get(SelfAssessment, made).workspace_id == B


@pytest.mark.parametrize("url", ["/matches/new", "/clips/new", "/self-assessments/new"])
def test_a_form_for_new_content_needs_a_workspace(w, url):
    assert w.client.get(url).status_code == 200
    join(w.db, w.dual)
    r = w.client.get(url)
    assert (r.status_code, r.json()["detail"]) == (403, NO_WORKSPACE_MESSAGE)


@pytest.mark.parametrize("name", CREATE)
def test_nothing_is_created_without_a_workspace(w, name):
    model, call = CREATE[name]
    w.db.execute(delete(UploadSession))
    join(w.db, w.dual)
    before = set(w.db.scalars(select(model.id)))
    r = call(w, w.client)
    assert (r.status_code, r.json()["detail"]) == (403, NO_WORKSPACE_MESSAGE)
    assert set(w.db.scalars(select(model.id))) == before
    join(w.db, w.dual, A, roles=["coach", "referee"])
    assert call(w, w.client).status_code in (200, 201)


# ---------------------------------------------------------------------------------------------------------------
# Unfinished uploads of a removed member

def test_an_upload_left_in_a_former_workspace_does_not_block(w):
    db = w.db
    db.execute(delete(UploadSession))
    db.commit()
    kroki = category_named(db, "kroki")
    show(w, w.b)
    assert _standalone_upload(w.client, w.dual.id, kroki, "stary.mp4").status_code == 201
    assert _standalone_upload(w.client, w.dual.id, kroki, "nowy.mp4").status_code == 409
    assert get(w.client, "/api/upload-space")["active"]["filename"] == "stary.mp4"
    join(db, w.dual, A)
    assert get(w.client, "/api/upload-space")["active"] is None
    assert _standalone_upload(w.client, w.dual.id, kroki, "nowy.mp4").status_code == 201


# ---------------------------------------------------------------------------------------------------------------
# Every GET route is classified

SCOPED = "shows the current workspace (lists and the pickers of new content)"
OBJECT = "one object by id; the collections inside it follow the object's workspace (covered here and by the leak test)"
GLOBAL = "application-wide by design"

GET_ROUTES: dict[str, str] = {
    **dict.fromkeys((
        "/api/frontend/clips", "/api/frontend/matches", "/clips/export.zip", "/clips/new", "/matches/new",
        "/groups", "/sets", "/self-assessments", "/self-assessments/new", "/referees/{user_id}",
        "/api/upload-space"), SCOPED),
    "/notifications": "items of every workspace the user belongs to",
    "/notifications/bell": "counts every workspace the user belongs to",
    **dict.fromkeys((
        "/api/frontend/clips/{clip_id}", "/api/frontend/matches/{match_id}", "/api/videos/{video_id}/state",
        "/clips/{clip_id}/comments", "/clips/{clip_id}/download", "/clips/{clip_id}/file", "/groups/{group_id}",
        "/groups/{group_id}/review", "/matches/{match_id}/comments", "/matches/{match_id}/describe",
        "/matches/{match_id}/edit", "/matches/{match_id}/scoresheets/{scoresheet_id}/download",
        "/matches/{match_id}/scoresheets/{scoresheet_id}/file", "/self-assessments/{self_assessment_id}",
        "/self-assessments/{self_assessment_id}/edit", "/self-assessments/{self_assessment_id}/pdf",
        "/self-assessments/{self_assessment_id}/zip", "/sets/{set_id}", "/sets/{set_id}/clips/{clip_id}",
        "/sets/{set_id}/clips/{clip_id}/download", "/sheets/{sheet_id}", "/sheets/{sheet_id}/edit",
        "/uploads/{upload_id}/clip", "/videos/{video_id}/download", "/videos/{video_id}/edit",
        "/videos/{video_id}/stream", "/watch/{room_id}"), OBJECT),
    "/workspaces/{workspace_id}": OBJECT,
    **dict.fromkeys((
        "/api/frontend/clips/{clip_id}/workspace", "/api/frontend/groups/{group_id}/workspace",
        "/api/frontend/matches/{match_id}/workspace", "/api/frontend/self-assessments/{self_assessment_id}/workspace",
        "/api/frontend/sets/{set_id}/workspace", "/api/frontend/sheets/{sheet_id}/workspace",
        "/api/frontend/videos/{video_id}/workspace"), "only the workspace id of one object the user may open"),
    **dict.fromkeys(("/admin", "/admin/activity", "/admin/audit", "/admin/retention", "/admin/users",
                     "/admin/workspaces"),
                    f"{GLOBAL}: global administrators' operation of the whole installation"),
    **dict.fromkeys(("/admin/categories", "/admin/leagues", "/admin/sheet-elements", "/admin/tags"),
                    "shared dictionary; its usage counts follow the current workspace"),
    **dict.fromkeys(("/api/frontend/csrf", "/api/frontend/session", "/health", "/settings/notifications"),
                    f"{GLOBAL}: no workspace content"),
    "/api/status": f"{GLOBAL}: worker job counts without content",
    **dict.fromkeys(("/favicon.ico", "/favicon.svg", "/apple-touch-icon.png"), f"{GLOBAL}: the application's icons"),
    **dict.fromkeys(("/s/{code}", "/s/{code}/clips/{position}/download", "/s/{code}/clips/{position}/file",
                     "/s/{code}/video/download", "/s/{code}/video/file", "/s/{code}/zip"), "public share link"),
    **dict.fromkeys(("/set-password/{token}", "/unsubscribe/{token}", "/register/{token}"),
                    "the token is the proof; no content"),
    "/join/{token}": "the token is the proof; the name of the link's workspace only",
}


def test_every_get_route_is_classified():
    """A new GET route has to say whether it shows a collection, and if so which workspace's; a scoped one needs a
    two-workspace test above.
    """
    found = {path for method, path in ROUTES if method == "GET"}
    assert found - set(GET_ROUTES) == set(), "unclassified GET routes"
    assert set(GET_ROUTES) - found == set(), "stale entries"


def test_an_administrator_is_listed_as_a_referee_only_with_a_membership(w):
    viewer = user_named(w.db, w.a, "owner")
    assert referee_profile.referee_or_none(w.db, viewer, w.admin.id, A) is None
    join(w.db, w.admin, A, roles=["referee"])
    assert referee_profile.referee_or_none(w.db, viewer, w.admin.id, A) is not None
