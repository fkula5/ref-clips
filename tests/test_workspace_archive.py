"""An archived workspace is read-only and nothing in it is deleted (WS-08, app/archive.py).

The route list comes from the application: every route that can change something must be refused for an archived
workspace, or be listed with the reason why it is not.
"""
from __future__ import annotations

import hashlib
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select, update

from app import (accounts, activity, archive, busy, config, leagues, members, retention, security, share, tags, uploads,
                 watch, worker, workspaces)
from app import video as vid
from app.db import Base
from app.main import app
from app.models import (DEFAULT_WORKSPACE_ID, AuditEvent, AuthSession, Clip, GroupMember, Job, Match, Setting,
                        ShareLink, Tag, TrainingGroup, UploadSession, User, Video, Workspace, WorkspaceMember,
                        clip_tags)
from app.routers.invites import ARCHIVED
from app.storage import storage
from app.timeutil import utcnow
from tests.conftest import login_client
from tests.helpers import TUS, anon_csrf_headers, join, make_user, tus_metadata
from tests.test_workspace_isolation import (CASES, ID_FORMS, OTHER_WORKSPACE_ID, PATH_ID_KEYS, ROUTES, V2_KEYS,
                                           Caller, _call, _request, build_world,
                                            worlds)  # noqa: F401 - the isolation test's content, one workspace of it

SAFE = ("GET", "HEAD", "OPTIONS", "WS")
CHANGING = sorted(key for key in ROUTES if key[0] not in SAFE)
FILE_DIRS = ("uploads", "proxies", "clips", "scoresheets")

# ---------------------------------------------------------------------------------------------------------------
# State-changing routes that do not refuse because they cannot change anything of a workspace

ACCOUNT = "signing in and the account's own password: global"
PERSONAL = "concerns the signed-in user alone"
ACCOUNTS = "accounts are global; a new one joins a live workspace (test_new_accounts_go_to_a_live_workspace)"
DEACTIVATE = "switching accounts off and on, and their links: global"
DICTIONARY = "dictionary shared by all workspaces; an archived one keeps its texts and tags"
LOGS = "a log of refused uploads"
NEW_WORKSPACE = "makes another workspace"
RETENTION = "global setting; recalculation skips archived workspaces (test_retention_leaves_archived_recordings)"

NOT_WORKSPACE_WRITES: dict[tuple[str, str], str] = {
    ("POST", "/api/frontend/login"): ACCOUNT, ("POST", "/api/frontend/logout"): ACCOUNT,
    ("POST", "/forgot-password"): ACCOUNT, ("POST", "/set-password/{token}"): ACCOUNT,
    ("POST", "/api/frontend/session/workspace"): PERSONAL,
    ("POST", "/notifications/{notification_id}/read"): PERSONAL,
    ("POST", "/notifications/{notification_id}/open"): PERSONAL,
    ("POST", "/notifications/read-all"): PERSONAL,
    ("POST", "/settings/notifications"): PERSONAL, ("POST", "/settings/notifications/test"): PERSONAL,
    ("POST", "/unsubscribe/{token}"): PERSONAL,
    ("POST", "/admin/users"): ACCOUNTS, ("POST", "/admin/users/{user_id}/roles"): ACCOUNTS,
    ("POST", "/admin/users/{user_id}/active"): DEACTIVATE, ("POST", "/admin/users/{user_id}/invite"): DEACTIVATE,
    ("POST", "/admin/categories"): DICTIONARY, ("POST", "/admin/sheet-elements"): DICTIONARY,
    ("POST", "/admin/leagues"): DICTIONARY, ("POST", "/admin/tags"): DICTIONARY,
    **{("POST", f"/admin/{kind}/{{{ident}}}/{verb}"): DICTIONARY
       for kind, ident in (("categories", "category_id"), ("sheet-elements", "element_id"), ("leagues", "league_id"))
       for verb in ("update", "active", "move", "delete")},
    **{("POST", f"/admin/tags/{{tag_id}}/{verb}"): DICTIONARY for verb in ("update", "move", "delete")},
    ("POST", "/admin/retention"): RETENTION,
    ("POST", "/admin/retention/rejections/clear"): LOGS,
    ("POST", "/admin/retention/rejections/{rejection_id}/delete"): LOGS,
    ("POST", "/admin/workspaces"): NEW_WORKSPACE,
}

# ---------------------------------------------------------------------------------------------------------------
# Refused routes the isolation test has no request for: (url, request arguments, status, message)


def _refused(url: str, status: int = 403, message: str = archive.MESSAGE, **kwargs):
    return lambda ids, tokens: (url.format(**ids, **tokens), kwargs, status, message)


OTHER_REFUSED = {
    ("POST", "/matches"): _refused("/matches", data={"date": "2026-10-28", "level": "II liga", "cc_name": "Ktoś",
                                                     "u1_name": "Inny"}),
    ("POST", "/groups"): _refused("/groups", data={"name": "Nowa"}),
    ("POST", "/sets"): _refused("/sets", data={"name": "Nowy"}),
    ("POST", "/self-assessments/new"): _refused("/self-assessments/new"),
    ("POST", "/admin/videos/{video_id}/purge"): _refused("/admin/videos/{video}/purge"),
    ("POST", "/admin/activity/uploads/cancel"): lambda ids, tokens: (
        "/admin/activity/uploads/cancel", {"data": {"upload_id": activity.handle(ids["upload"])}}, 403,
        archive.MESSAGE),
    ("POST", "/join/{token}"): _refused("/join/{join}", 410, ARCHIVED),
    ("POST", "/join/{token}/email"): _refused("/join/{join}/email", 410, ARCHIVED,
                                              data={"email": "nowy@example.com"}),
    ("POST", "/register/{token}"): _refused(
        "/register/{register}", 410, ARCHIVED, data={"name": "Nowa Osoba", "password": "correct-horse-battery",
                                                     "password_repeat": "correct-horse-battery"}),
}

# Without the request check these need something to change, or the route would find nothing to write.
CHANGED_BODIES = {
    ("POST", "/api/videos/{video_id}/marks"): {"json": {"time_sec": 320, "period": "Q3"}},
    ("POST", "/sheets/{sheet_id}/edit"): {"data": {"action": "save", "result": "70:68"}},
    ("POST", "/self-assessments/{self_assessment_id}/edit"): {"data": {"action": "manual"}},
    ("POST", "/workspaces/{workspace_id}/self-assessment-form"): {"data": {"active": "0"}},
}

# Refused before the route runs, although they would write nothing.
READ_ONLY_POSTS = {
    ("POST", "/api/videos/{video_id}/notes/parse"), ("POST", "/api/videos/{video_id}/notes/preview"),
    ("POST", "/api/matches/{match_id}/notes/parse"), ("POST", "/videos/{video_id}/notes/commit"),
}


def _files() -> dict[str, str]:
    return {str(path.relative_to(config.DATA_DIR)): hashlib.sha256(path.read_bytes()).hexdigest()
            for sub in FILE_DIRS for path in sorted((config.DATA_DIR / sub).glob("*")) if path.is_file()}


def _rows(db) -> dict[str, set[str]]:
    """Everything the workspace holds, and the queue of work on it."""
    db.expire_all()
    names = [name for name in (*archive.GUARDED, "jobs") if name != "workspace_registrations"]
    found = {name: {repr(tuple(row)) for row in db.execute(select(Base.metadata.tables[name]))} for name in names}
    db.rollback()
    return found


@pytest.fixture()
def archived(worlds, mailbox, monkeypatch):  # noqa: F811
    """Of two workspaces with content of every kind, the second is archived. Its owner is also a global
    administrator, so nothing but the archive can refuse them.
    """
    from app import invites

    db, world = worlds.db, worlds.b
    world.owner.set_admin(True)
    db.commit()
    workspace = db.get(Workspace, world.workspace_id)
    link, join_token = invites.create_link(db, workspace, world.owner)
    pending = invites.request_registration(db, link, "rejestracja@example.com", "10.0.0.2")
    register_token = pending.context["link"].rsplit("/register/", 1)[1]
    _link, share_code = share.create_link(db, world.owner, [str(world.clip.id)], str(config.SHARE_DAYS[0]))
    caller = Caller(db, world.owner)
    members.archive(db, workspace)
    session = caller.main.post("/api/frontend/session/workspace", data={"workspace_id": str(workspace.id)})
    assert session.status_code == 200, session.text
    yield type("Archived", (), {"db": db, "world": world, "owner": caller, "workspace": workspace,
                                "tokens": {"join": join_token, "register": register_token, "share": share_code}})


def _requests(key, archived):
    """Every request there is for a route: (send, expected status, expected message)."""
    method, path = key
    ids, caller = archived.world.ids, archived.owner
    if key in OTHER_REFUSED:
        url, kwargs, status, message = OTHER_REFUSED[key](ids, archived.tokens)
        client = caller.main
        if path.startswith(("/join/{token}/", "/register/")):
            client = TestClient(app)
            kwargs = {**kwargs, "headers": anon_csrf_headers(client)}
        yield lambda: client.request(method, url, follow_redirects=False, **kwargs), status, message
        return
    for case in CASES.get(key, ()):
        yield lambda case=case: _call(caller, method, path, case, ids), 403, archive.MESSAGE


def test_every_changing_route_is_refused_or_explained():
    """A new route must be refused (with a request here or in the isolation test) or listed with a reason."""
    listed = set(archive.EXEMPT_ROUTES) | set(NOT_WORKSPACE_WRITES)
    requested = set(OTHER_REFUSED) | set(CASES)
    assert set(CHANGING) - listed - requested == set(), "classify the new route"
    assert not set(archive.EXEMPT_ROUTES) & set(NOT_WORKSPACE_WRITES)
    assert not set(OTHER_REFUSED) & (listed | set(CASES))
    assert listed | set(OTHER_REFUSED) <= set(CHANGING), "stale entries"
    assert all(archive.EXEMPT_ROUTES.values()) and all(NOT_WORKSPACE_WRITES.values())


REFUSED = [key for key in CHANGING if key not in archive.EXEMPT_ROUTES and key not in NOT_WORKSPACE_WRITES]


@pytest.mark.parametrize("key", REFUSED, ids=" ".join)
def test_a_write_to_an_archived_workspace_is_refused(archived, key):
    requests = list(_requests(key, archived))
    assert requests, "no request for this route"
    rows, files = _rows(archived.db), _files()
    for send, status, message in requests:
        response = send()
        assert response.status_code == status, f"{response.status_code} {response.text}"
        assert message in response.text
    assert _rows(archived.db) == rows
    assert _files() == files


@pytest.mark.parametrize("form", ID_FORMS)
@pytest.mark.parametrize("key", [key for key in REFUSED if key in CASES and "_id}" in key[1]], ids=" ".join)
def test_a_respelled_id_is_refused_by_the_request_check(archived, key, form):
    """FastAPI reads "1.0", "+1" and " 1" as 1, so the check has to as well."""
    ids = {name: form.format(value) if name in PATH_ID_KEYS else value for name, value in archived.world.ids.items()}
    method, path = key
    rows, files = _rows(archived.db), _files()
    for case in CASES[key]:
        url = _request(case, path, ids)[0]
        kwargs = _request(case, path, archived.world.ids)[1]
        client = archived.owner.v2 if key in V2_KEYS else archived.owner.main
        response = client.request(method, url, follow_redirects=False, **kwargs)
        # The route itself may not know the spelling; it must never act on it.
        assert response.status_code == 404 or (response.status_code, archive.MESSAGE in response.text) == (403, True), \
            f"{url} {response.status_code} {response.text}"
    assert _rows(archived.db) == rows
    assert _files() == files


@pytest.mark.parametrize("key", [key for key in REFUSED if key not in READ_ONLY_POSTS], ids=" ".join)
def test_the_data_layer_refuses_without_the_request_check(archived, monkeypatch, key):
    """The check on the path ids is a convenience: a route it does not recognise must still change nothing."""
    monkeypatch.setattr(archive, "PATH_OBJECTS", {})
    rows, files = _rows(archived.db), _files()
    if key in CHANGED_BODIES:
        url = key[1].format(video_id=archived.world.ids["video"], sheet_id=archived.world.ids["sheet"],
                            self_assessment_id=archived.world.ids["assessment"],
                            workspace_id=archived.world.ids["workspace"])
        response = archived.owner.main.post(url, **CHANGED_BODIES[key])
        assert (response.status_code, response.json()["detail"]) == (403, archive.MESSAGE), response.text
    for send, *_ in _requests(key, archived):
        send()  # some find nothing to write and answer 200
    assert _rows(archived.db) == rows
    after = _files()
    if key[0] == "PATCH":  # bytes past the recorded offset are cut off by the next chunk
        after = {name: files.get(name, value) for name, value in after.items()}
    assert after == files


def test_a_member_without_the_admin_role_is_refused_too(archived):
    db, world = archived.db, archived.world
    world.owner.set_admin(False)
    db.commit()
    ids = world.ids
    for method, url in (("POST", f"/clips/{ids['clip']}/rating"), ("POST", f"/matches/{ids['match']}/comments"),
                        ("POST", f"/api/videos/{ids['video']}/markers/undo")):
        response = archived.owner.main.request(method, url)
        assert (response.status_code, response.json()["detail"]) == (403, archive.MESSAGE), url


def test_the_refusal_does_not_reveal_a_foreign_object(archived):
    db = archived.db
    outsider = make_user(db, ["coach"], email="obcy@example.com", name="Obcy")
    client, ids = login_client(db, outsider), archived.world.ids
    for url in (f"/matches/{ids['match']}/delete", f"/groups/{ids['group']}/delete", f"/sets/{ids['set']}/delete",
                f"/workspaces/{ids['workspace']}/invites"):
        assert client.post(url).status_code == 404, url


def test_reading_playing_and_downloading_stay(archived):
    db, world, client = archived.db, archived.world, archived.owner.main
    ids = world.ids
    for path in (
            "/api/frontend/matches", "/api/frontend/clips", f"/api/frontend/matches/{ids['match']}",
            f"/api/frontend/clips/{ids['clip']}", f"/videos/{ids['video']}/stream",
            f"/videos/{ids['video']}/download", f"/clips/{ids['clip']}/file", f"/clips/{ids['clip']}/download",
            f"/matches/{ids['match']}/comments", f"/matches/{ids['match']}/scoresheets/{ids['scoresheet']}/download",
            f"/sheets/{ids['sheet']}", f"/self-assessments/{ids['assessment']}/pdf",
            f"/self-assessments/{ids['submitted_assessment']}/zip", f"/sets/{ids['set']}",
            f"/sets/{ids['set']}/clips/{ids['clip']}/download", f"/groups/{ids['group']}",
            f"/matches/{ids['match']}/describe", f"/api/videos/{ids['video']}/state",
            f"/workspaces/{ids['workspace']}", "/sets", "/groups", "/self-assessments", "/admin/retention",
            "/admin/activity"):
        assert client.get(path).status_code == 200, path
    assert archived.owner.v2.get("/clips/export.zip", params={"match_id": ids["match"]}).status_code == 200
    assert client.post(f"/api/videos/{ids['video']}/watch").status_code == 200  # playing together


def test_no_reading_route_runs_into_the_guard(archived):
    """A GET that writes content would break reading an archived workspace."""
    rows, files = _rows(archived.db), _files()
    for method, path in sorted(key for key in CASES if key[0] in ("GET", "HEAD")):
        for case in CASES[(method, path)]:
            response = _call(archived.owner, method, path, case, archived.world.ids)
            assert response.status_code < 500 and archive.MESSAGE.encode() not in response.content, (path, response.text)
    assert _rows(archived.db) == rows
    assert _files() == files


def test_an_upload_streaming_at_the_moment_of_archiving_stops(archived, monkeypatch):
    monkeypatch.setattr(archive, "PATH_OBJECTS", {})  # the request got past the check before the workspace closed
    db, upload_id = archived.db, archived.world.ids["upload"]
    response = archived.owner.main.patch(f"/uploads/{upload_id}", content=b"abc", headers={
        **TUS, "Upload-Offset": "0", "Content-Type": "application/offset+octet-stream"})
    assert (response.status_code, response.json()["detail"]) == (403, archive.MESSAGE)
    db.expire_all()
    assert db.get(UploadSession, upload_id).offset_bytes == 0 and storage.exists(uploads.part_key(upload_id))


def test_the_screens_offer_nothing_that_would_be_refused(archived):
    client, ids = archived.owner.main, archived.world.ids
    user = client.get("/api/frontend/session").json()["user"]
    assert user["workspace"] == {"id": ids["workspace"], "name": "RC 2026/27", "archived": True}
    assert not user["can_create_match"] and not user["can_add_standalone_clip"]

    match = client.get(f"/api/frontend/matches/{ids['match']}").json()
    assert not any(match[flag] for flag in ("can_edit", "can_delete", "can_upload", "can_describe", "can_comment",
                                             "pending"))
    documents = match["documents"]
    assert not documents["can_start_sheet"] and not documents["can_start_assessment"]
    assert not documents["protocol"]["can_manage"] and match["upload"] is None
    assert not any(item["can_edit"] for item in (*documents["sheets"], *documents["assessments"]))
    video = match["videos"][0]
    assert not video["can_edit"] and not video["can_delete"] and not video["sharing"]["can_create"]
    assert video["can_play"] and video["can_download"] and video["expires_on"] is None
    assert not any(clip["shareable"] for clip in match["clips"]["items"])

    clip = client.get(f"/api/frontend/clips/{ids['clip']}").json()
    assert clip["editor"] is None and clip["set_choices"] is None and clip["adjust"] is None
    assert not clip["can_delete"] and not clip["can_rate"] and not clip["can_comment"]
    assert not clip["sharing"]["can_create"] and all(link["can_revoke"] for link in clip["sharing"]["links"])
    assert not any(item["can_edit"] or item["can_delete"] for item in (*clip["comments"], *clip["ratings"]))

    state = client.get(f"/api/videos/{ids['video']}/state").json()
    assert not state["can_mark"] and not state["can_clip"] and not state["can_range"]
    assert not state["missing_periods"] and not video["missing_periods"]
    assert not any(marker["can_delete"] for marker in state["clips"])
    sheet = client.get(f"/sheets/{ids['sheet']}").json()
    assert not sheet["can_edit"] and not sheet["can_publish"] and not sheet["can_delete"]
    assessment = client.get(f"/self-assessments/{ids['assessment']}").json()
    assert not assessment["can_edit"] and not assessment["can_delete"]
    assert not client.get("/self-assessments").json()["can_create"]
    assert not client.get("/sets").json()["can_edit"] and not client.get(f"/sets/{ids['set']}").json()["can_edit"]
    assert not client.get("/groups").json()["can_create"]
    assert not client.get(f"/groups/{ids['group']}").json()["can_manage"]
    assert not client.get(f"/matches/{ids['match']}/describe").json()["can_edit"]
    page = client.get(f"/workspaces/{ids['workspace']}").json()
    assert page["archived"] and page["can_archive"] and page["accounts"] is None
    assert not any(member["can_change_coach"] or member["can_change_referee"] for member in page["items"])


def test_public_links_keep_working_until_revoked(archived):
    db, code = archived.db, archived.tokens["share"]
    link = db.scalar(select(ShareLink).where(ShareLink.token_hash == security.hash_token(code)))
    anonymous = TestClient(app)
    assert anonymous.get(f"/s/{code}").status_code == 200  # counts a view, which is allowed
    assert anonymous.get(f"/s/{code}/clips/1/file").status_code == 200
    db.expire_all()
    assert link.view_count == 1
    assert archived.owner.main.post(f"/share-links/{link.id}/revoke").status_code == 204
    assert anonymous.get(f"/s/{code}/clips/1/file").status_code in (404, 410)


def test_reducing_access_stays_possible(archived):
    db, world, client = archived.db, archived.world, archived.owner.main
    ids, base = world.ids, f"/workspaces/{world.workspace_id}"
    colleague = db.get(User, ids["colleague"])
    mine = db.get(UploadSession, ids["upload"])
    with archive.writes_allowed(db):
        db.add(GroupMember(group_id=ids["group"], user_id=ids["newcomer"], role="referee"))
        workspace = db.get(Workspace, world.workspace_id)
        workspace.coordinator_id = ids["mate"]
        db.commit()
    assert client.post(f"{base}/members/{colleague.id}/remove").status_code == 200
    # The only leader left could be handed over to the coordinator; an archived workspace hands nothing over.
    assert client.post(f"{base}/members/{world.owner.id}/remove").status_code == 200
    db.expire_all()
    assert db.get(WorkspaceMember, (world.workspace_id, world.owner.id)) is None
    group = db.get(TrainingGroup, ids["group"])
    assert not group.coaches and ids["mate"] in {member.user_id for member in group.members}
    assert db.get(UploadSession, mine.id) is not None and storage.exists(uploads.part_key(mine.id))
    assert client.post(f"{base}/requests/{ids['applicant']}/reject").status_code == 200
    assert client.post(f"{base}/invites/{ids['invite']}/revoke").status_code == 200
    assert client.post(f"/admin/users/{ids['mate']}/active", data={"active": "0"}).status_code == 200


def test_invite_links_take_nobody_in(archived):
    db, tokens = archived.db, archived.tokens
    visitor = login_client(db, make_user(db, [], email="gosc@example.com"))
    for path in (f"/join/{tokens['join']}", f"/register/{tokens['register']}"):
        response = visitor.get(path)
        assert (response.status_code, response.json()["detail"]) == (410, ARCHIVED), path
    assert visitor.post(f"/join/{tokens['join']}").status_code == 410
    approve = archived.owner.main.post(
        f"/workspaces/{archived.workspace.id}/requests/{archived.world.ids['applicant']}/approve")
    assert (approve.status_code, approve.json()["detail"]) == (403, archive.MESSAGE)


# ---------------------------------------------------------------------------------------------------------------
# Archiving and restoring


@pytest.fixture()
def second(db):
    workspace = Workspace(id=OTHER_WORKSPACE_ID, name="RC 2026/27", self_assessment_form=True)
    db.add(workspace)
    db.commit()
    return workspace


def test_only_an_administrator_archives_and_restores(db, second):
    coordinator = make_user(db, ["coach"], email="koordynator@example.com")
    join(db, coordinator, second.id)
    second.coordinator_id = coordinator.id
    db.commit()
    boss = make_user(db, ["admin"], email="szef@example.com")
    theirs, admin = login_client(db, coordinator), login_client(db, boss)
    url = f"/workspaces/{second.id}"

    assert theirs.post(f"{url}/archive").status_code == 403
    assert admin.post(f"{url}/restore").status_code == 422  # not archived
    assert admin.post(f"{url}/archive").status_code == 200
    again = admin.post(f"{url}/archive")
    assert (again.status_code, again.json()["detail"]) == (403, archive.MESSAGE)
    assert theirs.post(f"{url}/restore").status_code == 403
    assert theirs.get(url).json()["can_archive"] is False
    assert admin.post(f"{url}/restore").status_code == 200
    db.expire_all()
    assert db.get(Workspace, second.id).archived_at is None

    done = [(event.action, event.user_id) for event in db.scalars(select(AuditEvent).order_by(AuditEvent.id))
            if event.action in ("workspace.archive", "workspace.restore") and event.status_code == 200]
    assert done == [("workspace.archive", boss.id), ("workspace.restore", boss.id)]


def test_the_default_selection_is_a_live_workspace(db, second):
    user = make_user(db, ["coach"])
    join(db, user, DEFAULT_WORKSPACE_ID, second.id)
    alone = make_user(db, [], email="sam@example.com")  # only in the one about to be archived
    client = login_client(db, user)
    assert client.get("/api/frontend/session").json()["user"]["workspace"]["id"] == DEFAULT_WORKSPACE_ID
    members.archive(db, db.get(Workspace, DEFAULT_WORKSPACE_ID))
    shown = client.get("/api/frontend/session").json()["user"]
    assert shown["workspace"]["id"] == second.id
    assert [item["archived"] for item in shown["workspaces"]] == [True, False]
    # It can still be chosen, and archiving it again forgets the choice.
    assert client.post("/api/frontend/session/workspace",
                       data={"workspace_id": str(DEFAULT_WORKSPACE_ID)}).status_code == 200
    assert client.get("/api/frontend/session").json()["user"]["workspace"]["archived"]
    members.restore(db, db.get(Workspace, DEFAULT_WORKSPACE_ID))
    members.archive(db, db.get(Workspace, DEFAULT_WORKSPACE_ID))
    assert client.get("/api/frontend/session").json()["user"]["workspace"]["id"] == second.id

    assert login_client(db, alone).get("/api/frontend/session").json()["user"]["workspace"]["archived"]


def test_an_administrator_without_memberships_lands_in_a_live_workspace(db, second):
    boss = make_user(db, ["admin"], email="szef@example.com")
    join(db, boss)
    session = AuthSession(user_id=boss.id)
    members.archive(db, db.get(Workspace, DEFAULT_WORKSPACE_ID))
    assert workspaces.current(db, boss, session) == second.id
    members.archive(db, second)
    assert workspaces.current(db, boss, session) == DEFAULT_WORKSPACE_ID


def test_new_accounts_go_to_a_live_workspace(db, second, mailbox):
    boss = make_user(db, ["admin"], email="szef@example.com")
    client = login_client(db, boss)
    members.archive(db, db.get(Workspace, DEFAULT_WORKSPACE_ID))
    client.post("/api/frontend/session/workspace", data={"workspace_id": str(DEFAULT_WORKSPACE_ID)})
    page = client.get("/admin/users").json()
    assert (page["workspace"], page["current_archived"]) == ("RC 2026/27", True)
    form = {"email": "nowy@example.com", "name": "Nowy", "roles": ["referee"]}
    assert client.post("/admin/users", data=form).status_code == 201
    created = db.scalar(select(User).where(User.email == form["email"]))
    assert created.roles_in(second.id) == {"referee"} and not created.roles_in(DEFAULT_WORKSPACE_ID)

    members.archive(db, second)
    page = client.get("/admin/users").json()
    assert page["workspace"] is None
    refused = client.post("/admin/users", data={**form, "email": "inny@example.com"})
    assert refused.status_code == 422 and "zarchiwizowane" in refused.json()["detail"]
    assert client.post("/admin/users", data={"email": "admin2@example.com", "name": "Drugi",
                                             "roles": ["admin"]}).status_code == 201
    assert client.post("/admin/workspaces", data={"name": "Następna"}).status_code == 201


def test_the_command_line_creates_an_administrator_when_everything_is_archived(db):
    members.archive(db, db.get(Workspace, DEFAULT_WORKSPACE_ID))
    user, created = accounts.ensure_admin(db, email="root@example.com", name="Root", password="correct-horse-battery")
    assert created and user.is_admin and not user.member_rows


# ---------------------------------------------------------------------------------------------------------------
# Writes outside requests


def test_every_table_is_classified():
    names = set(Base.metadata.tables)
    assert names == set(archive.GUARDED) | set(archive.UNGUARDED), "a new table: say whether it is workspace content"
    assert not set(archive.GUARDED) & set(archive.UNGUARDED)
    assert all(archive.UNGUARDED.values())


def test_bulk_statements_are_guarded(archived):
    db, ids = archived.db, archived.world.ids
    for statement in (update(Match).where(Match.id == ids["match"]).values(level="x"),
                      delete(Clip).where(Clip.id == ids["clip"]),
                      update(Video).where(Video.id == ids["video"]).values(label="x")):
        with pytest.raises(archive.ArchivedError):
            db.execute(statement)
        db.rollback()
    db.execute(update(Video).where(Video.id == ids["video"]).values(proxy_bytes=9))
    db.execute(update(Match).where(Match.id == 999999).values(level="x"))  # nothing to change
    db.commit()


def test_a_tag_of_an_archived_clip_stays(archived):
    db, ids = archived.db, archived.world.ids
    tag = Tag(code="T1", name="Tag", position=10)
    db.add(tag)
    db.commit()
    with archive.writes_allowed(db):
        db.get(Clip, ids["clip"]).tags.append(tag)
        db.commit()
    with pytest.raises(tags.TagError, match="zarchiwizowanej"):
        tags.delete(db, tag)
    with pytest.raises(archive.ArchivedError):
        db.execute(delete(clip_tags).where(clip_tags.c.tag_id == tag.id))
    db.rollback()


def test_a_renamed_league_leaves_the_archive_as_it_was(archived):
    db, ids = archived.db, archived.world.ids
    league = leagues.ordered(db)[0]
    leagues.rename(db, league, "II liga kobiet")
    db.commit()
    db.expire_all()
    assert db.get(Match, ids["match"]).level == "II liga"


def _expire(db, ids):
    """Everything a cleanup could take: an expired recording and uploads silent for a week."""
    with archive.writes_allowed(db):
        video = db.get(Video, ids["video"])
        video.expires_at = utcnow() - timedelta(days=1)
        for key in ("upload", "loose_upload"):
            db.get(UploadSession, ids[key]).updated_at = utcnow() - timedelta(days=7)
        db.commit()


def test_the_maintenance_of_the_worker_changes_nothing(archived):
    db, ids = archived.db, archived.world.ids
    _expire(db, ids)
    rows, files = _rows(db), _files()
    db.execute(delete(Setting).where(Setting.key == retention.LAST_RUN_KEY))
    db.commit()
    worker.run_maintenance()
    assert _rows(db) == rows
    assert _files() == files


def test_retention_leaves_archived_recordings(archived):
    db, ids = archived.db, archived.world.ids
    _expire(db, ids)
    expires = db.get(Video, ids["video"]).expires_at
    retention.run_retention(db)
    retention.set_retention_days(db, 1, recalculate=True)
    db.expire_all()
    video = db.get(Video, ids["video"])
    assert video.expires_at == expires and video.purged_at is None and storage.exists(video.proxy_path)
    assert "zarchiwizowana" in retention.purge_blocker(db, video)


def test_restoring_resumes_the_clocks(archived):
    db, ids = archived.db, archived.world.ids
    with archive.writes_allowed(db):
        db.get(Workspace, archived.workspace.id).archived_at = utcnow() - timedelta(days=30)
        video = db.get(Video, ids["video"])
        video.expires_at = utcnow() - timedelta(days=20)  # ten days were left
        upload = db.get(UploadSession, ids["upload"])
        upload.updated_at = utcnow() - timedelta(days=30, hours=1)
        db.commit()
    members.restore(db, db.get(Workspace, archived.workspace.id))
    db.expire_all()
    left = db.get(Video, ids["video"]).expires_at - utcnow()
    assert timedelta(days=9, hours=23) < left <= timedelta(days=10)
    assert not uploads.is_stale(db.get(UploadSession, ids["upload"]))
    assert archived.owner.main.post(f"/matches/{ids['match']}/comments", data={"body": "x"}).status_code == 204


def test_an_upload_of_an_archived_workspace_does_not_block_a_new_one(archived, disk_room):
    db, world = archived.db, archived.world
    disk_room(10**12)  # the live workspace of the fixture holds reservations of its own
    with archive.writes_allowed(db):
        join(db, world.owner, DEFAULT_WORKSPACE_ID, world.workspace_id)
    assert uploads.active_upload(db, world.owner) is None
    client = archived.owner.main
    client.post("/api/frontend/session/workspace", data={"workspace_id": str(DEFAULT_WORKSPACE_ID)})
    match = client.post("/matches", data={"date": "2026-10-28", "level": "II liga", "cc_name": "A", "u1_name": "B"})
    assert match.status_code in (200, 201, 204, 303), match.text
    created = client.post("/uploads/", headers={**TUS, "Upload-Length": "10", "Upload-Metadata": tus_metadata(
        filename="a.mp4", match_id=db.scalar(select(Match.id).order_by(Match.id.desc())))})
    assert created.status_code == 201, created.text
    assert db.get(UploadSession, world.ids["upload"]) is not None


# ---------------------------------------------------------------------------------------------------------------
# Work queued or running at the moment of archiving


@pytest.fixture()
def queued(db, second, monkeypatch):
    """A recording waiting for conversion and a clip waiting to be cut, in the second workspace."""
    monkeypatch.setattr(vid, "ffmpeg_available", lambda: True)
    owner = make_user(db, ["coach"])
    join(db, owner, second.id)
    match = Match(date=utcnow().date(), level="II liga", workspace_id=second.id, team_a_name="A", team_b_name="B",
                  team_a_color="", team_b_color="")
    db.add(match)
    db.commit()
    with storage.open_write("uploads/original.mp4") as fh:
        fh.write(b"original")
    video = Video(match_id=match.id, status="queued", original_path="uploads/original.mp4", duration=600.0)
    db.add(video)
    db.commit()
    job = Job(type="transcode", video_id=video.id)
    db.add(job)
    db.commit()
    return match, video, job


def test_a_queued_job_waits_for_the_restore(db, second, queued):
    _match, video, job = queued
    members.archive(db, second)
    assert worker.claim_next(db, ("transcode", "cut")) is None
    assert _rows(db)["jobs"] and storage.exists(video.original_path)
    members.restore(db, second)
    assert worker.claim_next(db, ("transcode", "cut")).id == job.id


def test_a_held_job_does_not_hold_up_a_deployment(db, second, queued):
    assert busy.busy_items(db)
    members.archive(db, second)
    assert busy.busy_items(db) == []


def test_a_running_job_is_dropped_and_queued_again(db, second, queued, monkeypatch):
    """Archived while ffmpeg ran: the original stays, nothing of the result is recorded."""
    _match, video, job = queued

    def handler(session, claimed):
        running = session.get(Video, claimed.video_id)
        running.status = "processing"
        session.commit()
        members.archive(db, db.get(Workspace, second.id))
        running.status, running.original_path = "ready", None
        session.commit()

    monkeypatch.setitem(worker.HANDLERS, "transcode", handler)
    claimed = worker.claim_next(db, ("transcode",))
    worker.process_job(db, claimed)
    db.expire_all()
    job, video = db.get(Job, job.id), db.get(Video, video.id)
    assert (job.status, job.progress, job.started_at, job.error) == ("pending", 0.0, None, None)
    assert (video.status, video.original_path) == ("queued", "uploads/original.mp4")
    assert storage.exists(video.original_path)


def test_a_failing_job_of_an_archived_workspace_records_no_error(db, second, queued, monkeypatch):
    _match, video, job = queued

    def handler(session, claimed):
        members.archive(db, db.get(Workspace, second.id))
        raise RuntimeError("ffmpeg")

    monkeypatch.setitem(worker.HANDLERS, "transcode", handler)
    worker.process_job(db, worker.claim_next(db, ("transcode",)))
    db.expire_all()
    assert (db.get(Job, job.id).status, db.get(Video, video.id).error) == ("pending", None)


def test_an_interrupted_job_is_recovered_in_an_archived_workspace(db, second, queued):
    _match, video, job = queued
    job.status, video.status = "running", "processing"
    db.commit()
    members.archive(db, second)
    worker.recover_interrupted()
    db.expire_all()
    assert (db.get(Job, job.id).status, db.get(Video, video.id).status) == ("pending", "queued")


def test_a_clip_cut_after_archiving_is_not_recorded(archived):
    db, ids = archived.db, archived.world.ids
    with archive.writes_allowed(db):
        clip = db.get(Clip, ids["clip"])
        clip.status = "queued"
        job = Job(type="cut", video_id=clip.video_id, clip_id=clip.id, status="running")
        db.add(job)
        db.commit()
    files = _files()
    worker.process_job(db, job)
    db.expire_all()
    assert db.get(Job, job.id).status == "pending" and db.get(Clip, ids["clip"]).status == "queued"
    assert _files() == files
    watch.registry.rooms.clear()
