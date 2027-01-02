"""Leak test of object-level access by workspace.

Two workspaces hold the same kinds of content. The route list comes from the application, so a route that takes
an object id and has no case here fails. Every case sends one and the same request three times:

1. as a member of the other workspace (all non-admin roles): identical to the answer for a missing object, which
   is 404 everywhere but the upload creation (400, the id comes in its metadata);
2. as the owner of the object after their membership moved away: the same, so ownership does not help;
3. as that owner with the membership back: the expected success, so the 404s above come from the workspace
   check and not from a wrong id, an invalid body, a missing right or CSRF.
"""
from __future__ import annotations

import io
import re
import time
import zipfile
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, timedelta
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.routing import APIRoute, APIWebSocketRoute
from fastapi.testclient import TestClient
from sqlalchemy import delete, select
from starlette.exceptions import HTTPException
from starlette.routing import Mount
from starlette.websockets import WebSocketDisconnect

from app import config, invites, self_assessment_pdf, self_assessments, share, sharing, sheets, watch
from app.auth import PROTECTED
from app.main import app, http_error
from app.models import (DEFAULT_WORKSPACE_ID, Clip, Comment, GroupMember, Match, MatchOfficial, MatchScoresheet,
                        Notification, PeriodMark, Rating, SelfAssessment, SelfAssessmentClip, ShareLink, Sheet,
                        TrainingGroup, TrainingSet, TrainingSetClip, TrainingSetGroup, UploadSession, Video, Workspace,
                        WorkspaceMember)
from app.routers import clips_v2, videos
from app.storage import storage
from app.timeutil import utcnow
from tests.conftest import login_client
from tests.helpers import (TUS, category_named, join, make_match, make_ready_video, make_standalone_clip, make_upload,
                           make_user, mark_periods, tus_metadata)

OTHER_WORKSPACE_ID = 2
MISSING = 999999
ORIGIN = "http://testserver"

# ---------------------------------------------------------------------------------------------------------------
# Routes of the application

V2_ROUTERS = (clips_v2.router, videos.v2_router)  # mounted only with REFCLIPS_V2_FEATURES


def _walk(routes):
    for route in routes:
        if hasattr(route, "original_router"):
            assert not route.include_context.prefix, "teach the leak test about include prefixes"
            yield from _walk(route.original_router.routes)
        else:
            yield route


def application_routes() -> dict[tuple[str, str], object]:
    found: dict[tuple[str, str], object] = {}
    for route in _walk([*app.routes, *(r for router in V2_ROUTERS for r in router.routes)]):
        if isinstance(route, Mount):
            assert route.path == "/assets", f"unknown mount {route.path}"
        elif isinstance(route, APIWebSocketRoute):
            found[("WS", route.path)] = route
        else:
            assert isinstance(route, APIRoute), f"teach the leak test about {type(route).__name__}"
            for method in route.methods:
                found[(method, route.path)] = route
    return found


ROUTES = application_routes()

# ---------------------------------------------------------------------------------------------------------------
# Routes with an id in the path that deliberately do not check the workspace

PUBLIC_LINK = "public share link: works without login by design; creating and revoking it is scoped"
TOKEN = "public: the secret token in the URL is the proof"
ACCOUNTS = "accounts are global and managed by global administrators only"
DICTIONARY = "dictionary shared by all workspaces"
ADMIN_ONLY = "global administrators only, who reach every workspace"
INVITE = "invite links: the token is the proof; the page shows the workspace name and joining only asks (test_invites)"

ALLOWED: dict[tuple[str, str], str] = {
    **{(method, path): PUBLIC_LINK for method, path in (
        ("GET", "/s/{code}"), ("HEAD", "/s/{code}"), ("GET", "/s/{code}/video/file"),
        ("HEAD", "/s/{code}/video/file"), ("GET", "/s/{code}/video/download"),
        ("GET", "/s/{code}/clips/{position}/file"), ("HEAD", "/s/{code}/clips/{position}/file"),
        ("GET", "/s/{code}/clips/{position}/download"), ("GET", "/s/{code}/zip"))},
    **{(method, path): TOKEN for method, path in (
        ("GET", "/set-password/{token}"), ("POST", "/set-password/{token}"), ("GET", "/unsubscribe/{token}"),
        ("HEAD", "/unsubscribe/{token}"), ("POST", "/unsubscribe/{token}"))},
    **{(method, path): INVITE for method, path in (
        ("GET", "/join/{token}"), ("POST", "/join/{token}"), ("POST", "/join/{token}/email"),
        ("GET", "/register/{token}"), ("POST", "/register/{token}"))},
    ("GET", "/referees/{user_id}"): "an account, not a workspace object: see test_workspace_lists",
    ("POST", "/admin/users/{user_id}/roles"): ACCOUNTS,
    ("POST", "/admin/users/{user_id}/active"): ACCOUNTS,
    ("POST", "/admin/users/{user_id}/invite"): ACCOUNTS,
    **{("POST", f"/admin/categories/{{category_id}}/{verb}"): DICTIONARY
       for verb in ("update", "active", "move", "delete")},
    **{("POST", f"/admin/sheet-elements/{{element_id}}/{verb}"): DICTIONARY
       for verb in ("update", "active", "move", "delete")},
    **{("POST", f"/admin/leagues/{{league_id}}/{verb}"): DICTIONARY
       for verb in ("update", "active", "move", "delete")},
    **{("POST", f"/admin/tags/{{tag_id}}/{verb}"): DICTIONARY for verb in ("update", "move", "delete")},
    ("POST", "/admin/videos/{video_id}/purge"): ADMIN_ONLY,
    ("POST", "/admin/retention/rejections/{rejection_id}/delete"): ADMIN_ONLY,
}

# Routes without any object id. A new route has to be put here or get a case, so it cannot slip past the test.
NO_OBJECT_ID = {
    ("GET", "/health"), ("HEAD", "/health"), ("GET", "/api/status"),
    ("GET", "/favicon.ico"), ("HEAD", "/favicon.ico"), ("GET", "/favicon.svg"), ("HEAD", "/favicon.svg"),
    ("GET", "/apple-touch-icon.png"), ("HEAD", "/apple-touch-icon.png"),
    ("POST", "/forgot-password"),
    ("GET", "/api/frontend/csrf"), ("POST", "/api/frontend/login"), ("GET", "/api/frontend/session"),
    ("POST", "/api/frontend/logout"),
    ("GET", "/api/frontend/clips"), ("GET", "/api/frontend/matches"),  # lists: see test_workspace_lists
    ("GET", "/admin/workspaces"), ("POST", "/admin/workspaces"),
    ("GET", "/admin"), ("GET", "/admin/users"), ("POST", "/admin/users"), ("GET", "/admin/categories"),
    ("POST", "/admin/categories"), ("GET", "/admin/sheet-elements"), ("POST", "/admin/sheet-elements"),
    ("GET", "/admin/leagues"), ("POST", "/admin/leagues"), ("GET", "/admin/tags"), ("POST", "/admin/tags"),
    ("GET", "/admin/retention"), ("POST", "/admin/retention"), ("POST", "/admin/retention/rejections/clear"),
    ("GET", "/admin/activity"), ("POST", "/admin/activity/uploads/cancel"), ("GET", "/admin/audit"),
    ("GET", "/matches/new"), ("POST", "/matches"), ("OPTIONS", "/uploads/"), ("GET", "/api/upload-space"),
    ("GET", "/clips/new"), ("GET", "/self-assessments"), ("GET", "/self-assessments/new"),
    ("POST", "/self-assessments/new"), ("GET", "/notifications"), ("GET", "/notifications/bell"),
    ("POST", "/notifications/read-all"), ("GET", "/settings/notifications"), ("POST", "/settings/notifications"),
    ("POST", "/settings/notifications/test"), ("GET", "/groups"), ("POST", "/groups"), ("GET", "/sets"),
    ("POST", "/sets"),
}

# Every id a route declares as a query or body parameter, with what covers it.
DECLARED_IDS = {
    ("POST", "/share-links", "clip_ids"): "case",
    ("GET", "/clips/export.zip", "match_id"): "case",
    ("GET", "/clips/export.zip", "video_id"): "case",
    ("GET", "/clips/export.zip", "ids"): "case",
    ("GET", "/clips/export.zip", "category_id"): "shared dictionary",
    ("POST", "/clips/{clip_id}/sets", "set_id"): "test_a_foreign_set_cannot_be_chosen",
    ("POST", "/sets/{set_id}/groups", "group_id"): "test_a_foreign_group_cannot_be_pinned",
    ("GET", "/matches/{match_id}/describe", "video_id"): "only picks among the match's recordings",
    ("POST", "/clips/{clip_id}/update", "category_id"): "shared dictionary",
    ("POST", "/clips/{clip_id}/update", "tag_ids"): "shared dictionary",
    ("POST", "/groups/{group_id}/referees", "user_id"): "an account: see test_workspace_lists",
    ("POST", "/groups/{group_id}/coaches", "user_id"): "an account: see test_workspace_lists",
    ("POST", "/admin/activity/uploads/cancel", "upload_id"): ADMIN_ONLY,
    ("POST", "/api/frontend/session/workspace", "workspace_id"): "case",
    ("POST", "/workspaces/{workspace_id}/coordinator", "user_id"): "an account: see test_workspace_members",
    ("POST", "/workspaces/{workspace_id}/members", "user_id"): "an account: see test_workspace_members",
}

# ---------------------------------------------------------------------------------------------------------------
# Content


def _file(key: str, content: bytes) -> str:
    with storage.open_write(key) as fh:
        fh.write(content)
    return key


def _clip(db, video, owner, official_id, time_sec, *, described=True) -> Clip:
    long_ago = utcnow() - timedelta(hours=1)  # outside the double-click guards
    clip = Clip(match_id=video.match_id, video_id=video.id, author_id=owner.id, official_id=official_id,
                time_sec=time_sec, created_at=long_ago, category_id=category_named(db, "kroki"),
                described_at=long_ago if described else None, described_by_id=owner.id if described else None)
    db.add(clip)
    db.commit()
    if described:
        clip.clip_path = _file(f"clips/{clip.id}_v1.mp4", b"clip")
        clip.clip_version, clip.status = 1, "cut"
        db.commit()
    return clip


def build_world(db, workspace_id: int, tag: str) -> SimpleNamespace:
    """One workspace's content of every kind, all of it owned by one account with every non-admin role."""
    def account(kind, *roles):
        user = make_user(db, roles, email=f"{kind}-{tag}@example.com", name=f"{kind.title()} {tag.upper()}")
        join(db, user, workspace_id)
        return user

    owner = account("owner", "coach", "referee")
    mate = account("mate", "referee")
    colleague = account("colleague", "coach")
    newcomer = account("newcomer", "coach", "referee")

    match = make_match(db, officials=(("CC", owner), ("U1", mate)), created_by=owner)
    match.workspace_id = workspace_id
    db.commit()
    video = make_ready_video(db, match)
    video.created_by, video.size_bytes = owner.id, 9
    db.commit()
    mark_periods(db, video)
    cc = match.official("CC").id
    clip = _clip(db, video, owner, cc, 100.0)
    _clip(db, video, owner, cc, 200.0, described=False)  # something to undo and to describe

    standalone = make_standalone_clip(db, owner)
    standalone.match.workspace_id = workspace_id
    db.commit()

    comments = [Comment(clip_id=clip.id, author_id=owner.id, body="c", workspace_id=workspace_id),
                Comment(match_id=match.id, author_id=owner.id, body="m", workspace_id=workspace_id)]
    rating = Rating(clip_id=clip.id, coach_id=owner.id, verdict="correct", workspace_id=workspace_id)
    scoresheet = MatchScoresheet(match_id=match.id, path=_file(f"scoresheets/{tag}.pdf", b"%PDF-1.4 x"),
                                 original_filename="p.pdf", content_type="application/pdf", size_bytes=10,
                                 uploaded_by=owner.id)
    db.add_all([*comments, rating, scoresheet])
    db.commit()

    sheet, _ = sheets.create(db, match, owner, workspace_id)
    db.commit()
    assessment, _ = self_assessments.get_or_create(db, match, owner, workspace_id)
    db.commit()
    submitted = SelfAssessment(user_id=owner.id, workspace_id=workspace_id, status="submitted",
                               submitted_at=utcnow(), match_date=date(2026, 10, 1), league="II liga")
    draft = SelfAssessment(user_id=owner.id, workspace_id=workspace_id)
    db.add_all([submitted, draft])
    db.commit()

    group = TrainingGroup(name=f"G {tag}", workspace_id=workspace_id, created_by=owner.id)
    group.members = [GroupMember(user_id=owner.id, role="coach"), GroupMember(user_id=colleague.id, role="coach"),
                     GroupMember(user_id=mate.id, role="referee")]
    spare_group = TrainingGroup(name=f"H {tag}", workspace_id=workspace_id, created_by=owner.id)
    training_set = TrainingSet(name=f"Z {tag}", workspace_id=workspace_id, created_by=owner.id)
    spare_set = TrainingSet(name=f"Y {tag}", workspace_id=workspace_id, created_by=owner.id)
    db.add_all([group, spare_group, training_set, spare_set])
    db.commit()
    training_set.items.append(TrainingSetClip(clip_id=clip.id, position=1))
    training_set.pins.append(TrainingSetGroup(group_id=group.id))
    db.commit()

    notes = [
        Notification(recipient_id=owner.id, kind="rating", actor_id=mate.id, match_id=match.id, clip_id=clip.id,
                     verdict="correct"),
        Notification(recipient_id=owner.id, kind="group_added", actor_id=mate.id, group_id=group.id),
        Notification(recipient_id=owner.id, kind="self_assessment", actor_id=mate.id,
                     self_assessment_id=submitted.id),
    ]
    for note in notes:
        note.context_workspace_id = workspace_id
    db.add_all(notes)
    db.commit()

    clip_link, _ = share.create_link(db, owner, [str(clip.id)], str(config.SHARE_DAYS[0]))
    video_link, _ = share.create_video_link(db, owner, video, str(config.SHARE_DAYS[0]))

    upload = make_upload(db, owner, match, size=10, filename="a.mp4", upload_id=f"match-{tag}")
    upload.workspace_id = workspace_id
    loose = UploadSession(id=f"loose-{tag}", user_id=owner.id, filename="b.mp4", size_bytes=10,
                          reserved_bytes=10, updated_at=utcnow(), workspace_id=workspace_id,
                          metadata_json='{"standalone": {}}')
    db.add(loose)
    db.commit()
    storage.open_update(f"uploads/tus-{loose.id}.part").close()

    room = watch.registry.create(video.id, video.duration, owner.id, owner.name)

    applicant = make_user(db, [], email=f"applicant-{tag}@example.com", name=f"Applicant {tag.upper()}")
    applicant.member_rows = []
    db.commit()
    invite, _token = invites.create_link(db, db.get(Workspace, workspace_id), owner)
    invites.join(db, applicant, invite, "10.0.0.1")
    join_note = db.scalar(select(Notification).where(
        Notification.kind == "join_request", Notification.recipient_id == owner.id,
        Notification.workspace_id == workspace_id))
    ids = {
        "match": match.id, "video": video.id, "mark": video.marks[1].id, "clip": clip.id,
        "standalone_clip": standalone.id, "clip_comment": comments[0].id, "match_comment": comments[1].id,
        "rating": rating.id, "scoresheet": scoresheet.id, "sheet": sheet.id, "assessment": assessment.id,
        "submitted_assessment": submitted.id, "loose_assessment": draft.id, "group": group.id,
        "spare_group": spare_group.id, "set": training_set.id, "spare_set": spare_set.id,
        "rating_note": notes[0].id, "group_note": notes[1].id, "assessment_note": notes[2].id,
        "link": clip_link.id, "video_link": video_link.id, "upload": upload.id, "loose_upload": loose.id,
        "room": room.id, "mate": mate.id, "colleague": colleague.id, "newcomer": newcomer.id,
        "official": cc, "category": category_named(db, "kroki"), "owner": owner.id, "workspace": workspace_id,
        "applicant": applicant.id, "invite": invite.id, "join_note": join_note.id,
    }
    return SimpleNamespace(owner=owner, applicant=applicant, ids=ids, match=match, video=video, clip=clip,
                           workspace_id=workspace_id)


@pytest.fixture()
def worlds(db, monkeypatch):
    monkeypatch.setattr(self_assessment_pdf, "render_pdf", lambda sa: b"%PDF-1.4")
    watch.registry.rooms.clear()
    db.add(Workspace(id=OTHER_WORKSPACE_ID, name="RC 2026/27", self_assessment_form=True))
    db.commit()
    a = build_world(db, DEFAULT_WORKSPACE_ID, "a")
    b = build_world(db, OTHER_WORKSPACE_ID, "b")
    yield SimpleNamespace(a=a, b=b, db=db)
    watch.registry.rooms.clear()


def _missing(ids: dict) -> dict:
    return {key: MISSING if isinstance(value, int) else "missing" for key, value in ids.items()}


class Caller:
    """A logged-in client that also reaches the v2 routes, which the application does not mount by default."""

    def __init__(self, db, user):
        self.main = login_client(db, user)
        v2 = FastAPI()
        for router in V2_ROUTERS:
            v2.include_router(router, dependencies=PROTECTED)
        v2.add_exception_handler(HTTPException, http_error)
        self.v2 = TestClient(v2)
        self.v2.cookies.update(self.main.cookies)
        self.v2.headers.update(self.main.headers)


# ---------------------------------------------------------------------------------------------------------------
# Cases

PARAM_IDS = {
    "match_id": "match", "video_id": "video", "clip_id": "clip", "mark_id": "mark", "set_id": "set",
    "group_id": "group", "sheet_id": "sheet", "self_assessment_id": "assessment", "scoresheet_id": "scoresheet",
    "link_id": "link", "notification_id": "rating_note", "upload_id": "upload", "room_id": "room",
    "rating_id": "rating", "user_id": "mate", "workspace_id": "workspace", "invite_id": "invite",
}


@dataclass(frozen=True)
class Case:
    status: int = 200
    name: str = ""
    use: dict[str, str] = field(default_factory=dict)  # path parameter -> key of the world's ids
    body: Callable[[dict], dict] = lambda ids: {}
    hidden: int = 404  # the status of a missing object


def data(**values):
    return lambda ids: {"data": values}


def payload(**values):
    return lambda ids: {"json": values}


def tus(headers: dict | None = None, **rest):
    return lambda ids: {"headers": {**TUS, **(headers or {})}, **rest}


MATCH_FORM = lambda ids: {"data": {"date": "2026-10-28", "level": "II liga", "cc_user": str(ids["owner"]),
                                   "u1_name": "Ktoś Inny"}}
STANDALONE = {"clip_id": "standalone_clip"}
PDF_FILE = lambda ids: {"files": [("files", ("p.pdf", b"%PDF-1.4 y", "application/pdf"))]}


def comment_cases(method: str, scope: str, verb: str = "") -> list[Case]:
    body = data(body="x") if method == "POST" and verb != "delete" else (lambda ids: {})
    return [Case(200 if method == "GET" else 204, use={"comment_id": f"{scope}_comment"}, body=body)]


COMMENTED = (("clips", "clip"), ("matches", "match"))

CASES: dict[tuple[str, str], list[Case]] = {
    ("GET", "/api/frontend/clips/{clip_id}"): [Case(), Case(name="standalone", use=STANDALONE)],
    ("GET", "/api/frontend/matches/{match_id}"): [Case()],
    ("GET", "/matches/{match_id}/describe"): [Case()],
    ("GET", "/matches/{match_id}/edit"): [Case()],
    ("POST", "/matches/{match_id}"): [Case(body=MATCH_FORM)],
    ("POST", "/matches/{match_id}/delete"): [Case(204)],

    ("GET", "/videos/{video_id}/stream"): [Case()],
    ("GET", "/videos/{video_id}/download"): [Case()],
    ("POST", "/videos/{video_id}/retry"): [Case(409)],  # only after a failed conversion
    ("GET", "/videos/{video_id}/edit"): [Case()],
    ("POST", "/videos/{video_id}/update"): [Case(body=data(label="x", content_kind="full"))],
    ("POST", "/videos/{video_id}/delete"): [Case(204)],
    ("GET", "/api/videos/{video_id}/state"): [Case()],
    ("POST", "/api/videos/{video_id}/marks"): [Case(body=payload(time_sec=300, period="Q3"))],
    ("DELETE", "/api/marks/{mark_id}"): [Case()],
    ("POST", "/api/videos/{video_id}/markers"): [Case(body=payload(time_sec=300))],
    ("POST", "/api/videos/{video_id}/markers/undo"): [Case()],
    ("POST", "/api/videos/{video_id}/quick-clip"): [Case(body=payload(time_sec=300, text="x"))],
    ("POST", "/api/videos/{video_id}/clips"): [Case(201, body=payload(start=10, end=30))],
    ("POST", "/api/videos/{video_id}/notes/parse"): [Case(body=payload(text="1:00 x"))],
    ("POST", "/api/videos/{video_id}/notes/preview"): [Case(body=payload(text="1:00 x"))],
    ("POST", "/api/matches/{match_id}/notes/parse"): [Case(body=payload(text="1:00 x"))],
    ("POST", "/videos/{video_id}/notes/commit"): [Case(body=data(count="0"))],
    ("POST", "/api/videos/{video_id}/watch"): [Case()],
    ("GET", "/watch/{room_id}"): [Case(303)],

    ("POST", "/clips/{clip_id}/update"): [
        Case(204, body=lambda ids: {"data": {"official": str(ids["official"]), "description": "x",
                                             "category_id": str(ids["category"])}}),
        Case(204, "standalone", STANDALONE,
             lambda ids: {"data": {"league": "II liga", "function": "crew", "description": "x",
                                   "category_id": str(ids["category"])}})],
    ("POST", "/clips/{clip_id}/recut"): [Case(204)],
    ("POST", "/clips/{clip_id}/delete"): [Case(204), Case(204, "standalone", STANDALONE)],
    ("POST", "/clips/{clip_id}/adjust"): [Case(204, body=data(start="90", end="110"))],
    ("POST", "/api/clips/{clip_id}/range"): [Case(204, body=payload(start=90, end=110))],
    ("DELETE", "/api/clips/{clip_id}"): [Case(body=lambda ids: {"params": {"confirm": "true"}})],
    ("GET", "/clips/{clip_id}/file"): [Case(), Case(name="standalone", use=STANDALONE)],
    ("GET", "/clips/{clip_id}/download"): [Case(), Case(name="standalone", use=STANDALONE)],

    ("POST", "/clips/{clip_id}/rating"): [Case(204, body=data(verdict="debatable"))],
    ("POST", "/clips/{clip_id}/ratings/{rating_id}/edit"): [Case(204, body=data(verdict="debatable"))],
    ("POST", "/clips/{clip_id}/ratings/{rating_id}/delete"): [Case(204)],
    **{("GET", f"/{plural}/{{{kind}_id}}/comments"): comment_cases("GET", kind) for plural, kind in COMMENTED},
    **{("POST", f"/{plural}/{{{kind}_id}}/comments"): comment_cases("POST", kind) for plural, kind in COMMENTED},
    **{("POST", f"/{plural}/{{{kind}_id}}/comments/{{comment_id}}/{verb}"): comment_cases("POST", kind, verb)
       for plural, kind in COMMENTED for verb in ("edit", "delete")},

    ("POST", "/share-links/videos/{video_id}"): [Case(201, body=data(days=str(config.SHARE_DAYS[0])))],
    ("POST", "/share-links/{link_id}/revoke"): [Case(204), Case(204, "recording", {"link_id": "video_link"})],
    ("POST", "/share-links"): [Case(201, body=lambda ids: {"data": {"clip_ids": [str(ids["clip"])],
                                                                     "days": str(config.SHARE_DAYS[0])}})],

    ("POST", "/matches/{match_id}/sheets"): [Case()],
    ("GET", "/sheets/{sheet_id}"): [Case()],
    ("GET", "/sheets/{sheet_id}/edit"): [Case()],
    ("POST", "/sheets/{sheet_id}/edit"): [Case(body=data(action="save"))],
    ("POST", "/sheets/{sheet_id}/delete"): [Case()],

    ("POST", "/matches/{match_id}/self-assessments"): [Case()],
    ("GET", "/self-assessments/{self_assessment_id}"): [
        Case(), Case(name="without-match", use={"self_assessment_id": "loose_assessment"})],
    ("GET", "/self-assessments/{self_assessment_id}/pdf"): [Case()],
    ("GET", "/self-assessments/{self_assessment_id}/zip"): [
        Case(409),  # a draft has no ZIP
        Case(name="submitted", use={"self_assessment_id": "submitted_assessment"})],
    ("GET", "/self-assessments/{self_assessment_id}/edit"): [Case()],
    ("POST", "/self-assessments/{self_assessment_id}/edit"): [
        Case(body=data(action="save")),
        Case(name="without-match", use={"self_assessment_id": "loose_assessment"}, body=data(action="save"))],
    ("POST", "/self-assessments/{self_assessment_id}/delete"): [Case()],
    ("POST", "/self-assessments/{self_assessment_id}/reopen"): [Case(403)],  # administrators only

    ("POST", "/matches/{match_id}/scoresheets"): [Case(204, body=PDF_FILE)],
    ("GET", "/matches/{match_id}/scoresheets/{scoresheet_id}/file"): [Case()],
    ("GET", "/matches/{match_id}/scoresheets/{scoresheet_id}/download"): [Case()],
    ("POST", "/matches/{match_id}/scoresheets/{scoresheet_id}/delete"): [Case(204)],

    ("POST", "/notifications/{notification_id}/read"): [
        Case(204), Case(204, "group", {"notification_id": "group_note"}),
        Case(204, "self-assessment", {"notification_id": "assessment_note"}),
        Case(204, "join-request", {"notification_id": "join_note"})],
    ("POST", "/notifications/{notification_id}/open"): [
        Case(), Case(name="group", use={"notification_id": "group_note"}),
        Case(name="self-assessment", use={"notification_id": "assessment_note"}),
        Case(name="join-request", use={"notification_id": "join_note"})],

    ("POST", "/uploads/"): [Case(201, hidden=400, body=lambda ids: {"headers": {
        **TUS, "Upload-Length": "10", "Upload-Metadata": tus_metadata(filename="a.mp4", match_id=ids["match"])}})],
    ("HEAD", "/uploads/{upload_id}"): [
        Case(body=tus()), Case(name="without-match", use={"upload_id": "loose_upload"}, body=tus())],
    ("PATCH", "/uploads/{upload_id}"): [Case(204, body=tus(
        headers={"Upload-Offset": "0", "Content-Type": "application/offset+octet-stream"}, content=b"abc"))],
    ("DELETE", "/uploads/{upload_id}"): [
        Case(204, body=tus()), Case(204, "without-match", {"upload_id": "loose_upload"}, tus())],
    ("GET", "/uploads/{upload_id}/clip"): [
        Case(), Case(name="without-match", use={"upload_id": "loose_upload"})],
    ("POST", "/uploads/{upload_id}/notes"): [Case(body=payload(text="1:00 x"))],

    ("GET", "/groups/{group_id}"): [Case()],
    ("GET", "/groups/{group_id}/review"): [Case()],
    ("POST", "/groups/{group_id}/edit"): [Case(body=data(name="x"))],
    ("POST", "/groups/{group_id}/referees"): [Case(body=lambda ids: {"data": {"user_id": str(ids["newcomer"])}})],
    ("POST", "/groups/{group_id}/coaches"): [Case(body=lambda ids: {"data": {"user_id": str(ids["newcomer"])}})],
    ("POST", "/groups/{group_id}/referees/{user_id}/remove"): [Case()],
    ("POST", "/groups/{group_id}/coaches/{user_id}/remove"): [Case(use={"user_id": "colleague"})],
    ("POST", "/groups/{group_id}/delete"): [Case()],

    ("GET", "/sets/{set_id}"): [Case()],
    ("GET", "/sets/{set_id}/clips/{clip_id}"): [Case()],
    ("GET", "/sets/{set_id}/clips/{clip_id}/download"): [Case()],
    ("POST", "/sets/{set_id}/edit"): [Case(body=data(name="x"))],
    ("POST", "/sets/{set_id}/delete"): [Case()],
    ("POST", "/sets/{set_id}/clips/{clip_id}/note"): [Case(body=data(note="x"))],
    ("POST", "/sets/{set_id}/clips/{clip_id}/move"): [Case(body=data(direction="up"))],
    ("POST", "/sets/{set_id}/clips/{clip_id}/remove"): [Case()],
    ("POST", "/sets/{set_id}/groups"): [Case(body=lambda ids: {"data": {"group_id": str(ids["spare_group"])}})],
    ("POST", "/sets/{set_id}/groups/{group_id}/unpin"): [Case()],
    ("POST", "/clips/{clip_id}/sets"): [Case(body=lambda ids: {"data": {"set_id": str(ids["spare_set"])}})],

    **{("GET", f"/api/frontend/{plural}/{{{kind}_id}}/workspace"): [Case()] for plural, kind in (
        ("matches", "match"), ("videos", "video"), ("clips", "clip"), ("sets", "set"), ("groups", "group"),
        ("sheets", "sheet"))},
    ("GET", "/api/frontend/self-assessments/{self_assessment_id}/workspace"): [
        Case(), Case(name="without-match", use={"self_assessment_id": "loose_assessment"})],
    ("POST", "/api/frontend/session/workspace"): [
        Case(body=lambda ids: {"data": {"workspace_id": str(ids["workspace"])}})],
    # The owner is a coach there, neither its coordinator nor an administrator: 403 where only those may act.
    ("GET", "/workspaces/{workspace_id}"): [Case()],
    ("POST", "/workspaces/{workspace_id}/archive"): [Case(403)],  # administrators only
    ("POST", "/workspaces/{workspace_id}/restore"): [Case(403)],
    ("POST", "/workspaces/{workspace_id}/self-assessment-form"): [Case(403, body=data(active="0"))],
    ("POST", "/workspaces/{workspace_id}/coordinator"): [
        Case(403, body=lambda ids: {"data": {"user_id": str(ids["mate"])}})],
    ("POST", "/workspaces/{workspace_id}/members"): [
        Case(403, body=lambda ids: {"data": {"user_id": str(ids["mate"])}})],
    ("POST", "/workspaces/{workspace_id}/members/{user_id}/coach"): [Case(403, body=data(active="1"))],
    ("POST", "/workspaces/{workspace_id}/members/{user_id}/referee"): [Case(body=data(active="0"))],
    ("POST", "/workspaces/{workspace_id}/members/{user_id}/remove"): [Case()],
    ("POST", "/workspaces/{workspace_id}/invites"): [Case(201)],
    ("POST", "/workspaces/{workspace_id}/invites/{invite_id}/revoke"): [Case()],
    ("POST", "/workspaces/{workspace_id}/requests/{user_id}/approve"): [Case(use={"user_id": "applicant"})],
    ("POST", "/workspaces/{workspace_id}/requests/{user_id}/reject"): [Case(use={"user_id": "applicant"})],

    ("GET", "/clips/export.zip"): [
        Case(name=name, body=lambda ids, name=name, key=key: {"params": {name: ids[key]}})
        for name, key in (("match_id", "match"), ("video_id", "video"), ("ids", "clip"))],
}


def _path_params(path: str) -> list[str]:
    return re.findall(r"{(\w+)}", path)


def _leak_params():
    keys = sorted(key for key in ROUTES
                  if key[0] != "WS" and key not in ALLOWED and (_path_params(key[1]) or key in CASES))
    for key in keys:
        for index, case in enumerate(CASES.get(key) or [None]):
            label = case.name or str(index) if case else "no-case"
            yield pytest.param(key, case, id=f"{key[0]} {key[1]} [{label}]")


def _request(case: Case, path: str, ids: dict) -> tuple[str, dict]:
    values = {name: ids[case.use.get(name) or PARAM_IDS[name]] for name in _path_params(path)}
    return path.format(**values), case.body(ids)


def _call(caller: Caller, method: str, path: str, case: Case, ids: dict):
    url, kwargs = _request(case, path, ids)
    route_client = caller.v2 if (method, path) in V2_KEYS else caller.main
    return route_client.request(method, url, follow_redirects=False, **kwargs)


V2_KEYS = {(method, route.path) for router in V2_ROUTERS for route in router.routes for method in route.methods}


@pytest.mark.parametrize(("key", "case"), _leak_params())
def test_a_foreign_object_looks_missing(worlds, key, case):
    method, path = key
    assert case is not None, f"{method} {path} takes an object id: add a case (or an ALLOWED entry with a reason)"
    db, theirs = worlds.db, worlds.b
    stranger, owner = Caller(db, worlds.a.owner), Caller(db, theirs.owner)

    def assert_hidden(caller):
        absent = _call(caller, method, path, case, _missing(theirs.ids))
        found = _call(caller, method, path, case, theirs.ids)
        assert (found.status_code, found.content) == (case.hidden, absent.content), found.text
        assert absent.status_code == case.hidden, absent.text

    assert_hidden(stranger)
    # A pending member of that very workspace gets no further; without any role some routes refuse before looking.
    applicant = Caller(db, theirs.applicant)
    absent = _call(applicant, method, path, case, _missing(theirs.ids))
    found = _call(applicant, method, path, case, theirs.ids)
    assert (found.status_code, found.content) == (absent.status_code, absent.content), found.text
    assert found.status_code in (case.hidden, 403), found.text
    join(db, theirs.owner, DEFAULT_WORKSPACE_ID)
    assert_hidden(owner)
    join(db, theirs.owner, theirs.workspace_id)
    r = _call(owner, method, path, case, theirs.ids)
    assert r.status_code == case.status, f"a member must get {case.status}: {r.status_code} {r.text}"


def test_every_route_is_classified():
    """A new route must get a case, an allowlist entry with a reason, or a place among the routes without ids."""
    with_id = {key for key in ROUTES if _path_params(key[1])}
    without_id = set(ROUTES) - with_id
    covered = {key for key in CASES if key in with_id} | set(ALLOWED) | {("WS", "/ws/watch/{room_id}")}
    assert with_id - covered == set(), "routes with an id and no coverage"
    assert without_id - NO_OBJECT_ID - set(CASES) == set(), "routes not classified"
    stale = (set(CASES) | set(ALLOWED) | NO_OBJECT_ID) - set(ROUTES)
    assert stale == set(), "entries for routes that no longer exist"
    assert not set(CASES) & set(ALLOWED) and not set(CASES) & NO_OBJECT_ID
    assert all(ALLOWED.values())


def _declared_ids(dependant):
    for param in (*dependant.query_params, *dependant.body_params):
        if re.search(r"(^|_)ids?$", param.name):
            yield param.name
    for sub in dependant.dependencies:
        yield from _declared_ids(sub)


def test_every_id_in_a_query_or_body_is_accounted_for():
    """Ids read from a raw form or header are not visible here: `/uploads/` and the self-assessment rows have
    their own cases and tests.
    """
    declared = {(method, path, name) for (method, path), route in ROUTES.items() if method != "WS"
                for name in _declared_ids(route.dependant)}
    assert declared - set(DECLARED_IDS) == set(), "a new id parameter: scope it and say what covers it"
    assert set(DECLARED_IDS) - declared == set(), "stale entries"


@pytest.mark.parametrize("key", sorted(k for k, reason in ALLOWED.items() if reason in (ADMIN_ONLY, ACCOUNTS)),
                         ids=lambda key: " ".join(key))
def test_admin_only_exceptions_refuse_everybody_else(worlds, key):
    path = key[1].format(user_id=worlds.b.ids["mate"], video_id=worlds.b.ids["video"], rejection_id=1)
    assert Caller(worlds.db, worlds.a.owner).main.request(key[0], path).status_code == 403


# ---------------------------------------------------------------------------------------------------------------
# Shared matches (switch on): the matrix for a member of B only who is in the crew of A's match, viewing B

VIEW = "the match shows there"
OWN = "writes the viewing workspace's own rows"
HOME = "only the match's home workspace"
HIDDEN = "belongs to A alone"

SHARED: dict[tuple[str, str], str] = {
    **dict.fromkeys([
        ("GET", "/api/frontend/clips/{clip_id}"), ("GET", "/api/frontend/matches/{match_id}"),
        ("GET", "/videos/{video_id}/stream"), ("GET", "/api/videos/{video_id}/state"),
        ("POST", "/api/videos/{video_id}/watch"), ("GET", "/clips/{clip_id}/file"),
        ("GET", "/clips/{clip_id}/download"), ("GET", "/clips/export.zip"),
        *(("GET", f"/{plural}/{{{kind}_id}}/comments") for plural, kind in COMMENTED),
        ("GET", "/matches/{match_id}/scoresheets/{scoresheet_id}/file"),
        ("GET", "/matches/{match_id}/scoresheets/{scoresheet_id}/download"),
        *(("GET", f"/api/frontend/{plural}/{{{kind}_id}}/workspace") for plural, kind in (
            ("matches", "match"), ("videos", "video"), ("clips", "clip"))),
    ], VIEW),
    **dict.fromkeys([
        ("POST", "/clips/{clip_id}/rating"),
        *(("POST", f"/{plural}/{{{kind}_id}}/comments") for plural, kind in COMMENTED),
        ("POST", "/matches/{match_id}/sheets"), ("POST", "/matches/{match_id}/self-assessments"),
        ("POST", "/clips/{clip_id}/sets"),
    ], OWN),
    **dict.fromkeys([
        ("GET", "/matches/{match_id}/describe"), ("GET", "/matches/{match_id}/edit"),
        ("POST", "/matches/{match_id}"), ("POST", "/matches/{match_id}/delete"),
        ("GET", "/videos/{video_id}/download"), ("POST", "/videos/{video_id}/retry"),
        ("GET", "/videos/{video_id}/edit"), ("POST", "/videos/{video_id}/update"),
        ("POST", "/videos/{video_id}/delete"), ("POST", "/api/videos/{video_id}/marks"),
        ("DELETE", "/api/marks/{mark_id}"), ("POST", "/api/videos/{video_id}/markers"),
        ("POST", "/api/videos/{video_id}/markers/undo"), ("POST", "/api/videos/{video_id}/quick-clip"),
        ("POST", "/api/videos/{video_id}/clips"), ("POST", "/api/videos/{video_id}/notes/parse"),
        ("POST", "/api/videos/{video_id}/notes/preview"), ("POST", "/api/matches/{match_id}/notes/parse"),
        ("POST", "/videos/{video_id}/notes/commit"), ("POST", "/clips/{clip_id}/update"),
        ("POST", "/clips/{clip_id}/recut"), ("POST", "/clips/{clip_id}/delete"),
        ("POST", "/clips/{clip_id}/adjust"), ("POST", "/api/clips/{clip_id}/range"),
        ("DELETE", "/api/clips/{clip_id}"), ("POST", "/share-links/videos/{video_id}"), ("POST", "/share-links"),
        ("POST", "/uploads/"),
        ("POST", "/matches/{match_id}/scoresheets"),
        ("POST", "/matches/{match_id}/scoresheets/{scoresheet_id}/delete"),
    ], HOME),
    **dict.fromkeys([
        ("GET", "/watch/{room_id}"), ("POST", "/share-links/{link_id}/revoke"),
        ("POST", "/clips/{clip_id}/ratings/{rating_id}/edit"),
        ("POST", "/clips/{clip_id}/ratings/{rating_id}/delete"),
        *(("POST", f"/{plural}/{{{kind}_id}}/comments/{{comment_id}}/{verb}")
          for plural, kind in COMMENTED for verb in ("edit", "delete")),
        ("GET", "/sheets/{sheet_id}"), ("GET", "/sheets/{sheet_id}/edit"), ("POST", "/sheets/{sheet_id}/edit"),
        ("POST", "/sheets/{sheet_id}/delete"),
        *((method, f"/self-assessments/{{self_assessment_id}}{tail}") for method, tail in (
            ("GET", ""), ("GET", "/pdf"), ("GET", "/zip"), ("GET", "/edit"), ("POST", "/edit"), ("POST", "/delete"),
            ("POST", "/reopen"))),
        ("POST", "/notifications/{notification_id}/read"), ("POST", "/notifications/{notification_id}/open"),
        ("HEAD", "/uploads/{upload_id}"), ("PATCH", "/uploads/{upload_id}"), ("DELETE", "/uploads/{upload_id}"),
        ("GET", "/uploads/{upload_id}/clip"), ("POST", "/uploads/{upload_id}/notes"),
        *(("GET", f"/groups/{{group_id}}{tail}") for tail in ("", "/review")),
        *(("POST", f"/groups/{{group_id}}/{tail}") for tail in (
            "edit", "referees", "coaches", "referees/{user_id}/remove", "coaches/{user_id}/remove", "delete")),
        ("GET", "/sets/{set_id}"), ("GET", "/sets/{set_id}/clips/{clip_id}"),
        ("GET", "/sets/{set_id}/clips/{clip_id}/download"),
        *(("POST", f"/sets/{{set_id}}/{tail}") for tail in (
            "edit", "delete", "clips/{clip_id}/note", "clips/{clip_id}/move", "clips/{clip_id}/remove", "groups",
            "groups/{group_id}/unpin")),
        *(("GET", f"/api/frontend/{plural}/{{{kind}_id}}/workspace") for plural, kind in (
            ("sets", "set"), ("groups", "group"), ("sheets", "sheet"),
            ("self-assessments", "self_assessment"))),
        ("POST", "/api/frontend/session/workspace"), ("GET", "/workspaces/{workspace_id}"),
        *(("POST", f"/workspaces/{{workspace_id}}/{tail}") for tail in (
            "archive", "restore", "self-assessment-form", "coordinator", "members", "members/{user_id}/coach",
            "members/{user_id}/referee", "members/{user_id}/remove", "invites", "invites/{invite_id}/revoke",
            "requests/{user_id}/approve", "requests/{user_id}/reject")),
    ], HIDDEN),
}

SHARED_CONTENT = (Match, Video, Clip, PeriodMark, MatchScoresheet, ShareLink, Rating, Comment, Sheet, SelfAssessment,
                  UploadSession, TrainingSetClip)


def _snapshot(db) -> list:
    db.expire_all()
    return [sorted(tuple(map(str, row)) for row in db.execute(select(model.__table__))) for model in SHARED_CONTENT]


@pytest.fixture()
def shared(worlds, monkeypatch):
    monkeypatch.setattr(config, "SHARED_MATCHES", True)
    db = worlds.db
    visitor = make_user(db, [], email="visitor@example.com", name="Gość")
    join(db, visitor, OTHER_WORKSPACE_ID, roles=("coach", "referee"))
    worlds.a.match.officials.append(MatchOfficial(function="U2", user_id=visitor.id))
    db.commit()
    watch.registry.rooms[worlds.a.ids["room"]].workspace_id = DEFAULT_WORKSPACE_ID
    worlds.visitor = visitor
    return worlds


def _shared_params():
    for param in _leak_params():
        key, case = param.values
        if key in SHARED:
            yield param


def test_the_shared_matrix_covers_every_case():
    assert set(SHARED) == set(CASES)


@pytest.mark.parametrize(("key", "case"), _shared_params())
def test_a_shared_match_from_another_workspace(shared, key, case):
    method, path = key
    db, theirs = shared.db, shared.a
    visitor = Caller(db, shared.visitor)
    alone = case.name in ("standalone", "without-match")  # no match, so nothing of it is shared
    expected = HIDDEN if alone else SHARED[key]
    ids = theirs.ids
    if key == ("POST", "/clips/{clip_id}/sets"):
        case = Case(body=data(new_name="Z B"))
    before = _snapshot(db)

    if expected == HIDDEN:
        # A row of A under a parent that does show: only the row has to look missing.
        row = next((key for key in (case.use.get(name) or PARAM_IDS[name] for name in _path_params(path))
                    if key in ("rating", "clip_comment", "match_comment")), None)
        absent = _call(visitor, method, path, case, {**ids, row: MISSING} if row else _missing(ids))
        found = _call(visitor, method, path, case, ids)
        assert (found.status_code, found.content) == (case.hidden, absent.content), found.text
        assert _snapshot(db) == before
        return
    r = _call(visitor, method, path, case, ids)
    if expected == HOME:
        assert r.status_code == 403 and sharing.HOME_ONLY_MESSAGE in r.text, (r.status_code, r.text)
        assert _snapshot(db) == before
    else:
        assert r.status_code == case.status, f"{r.status_code} {r.text}"


def _home_only_params():
    """Routes of a match that only its home workspace may use."""
    return [p for p in _shared_params() if SHARED[p.values[0]] == HOME
            and p.values[1].name not in ("standalone", "without-match")]


PATH_ID_KEYS = {"match", "video", "mark", "clip", "scoresheet", "link"}


# Spellings FastAPI reads as the same integer.
ID_FORMS = ("{}.0", "+{}", "%20{}")


@pytest.mark.parametrize("form", ID_FORMS)
@pytest.mark.parametrize(("key", "case"), _home_only_params())
def test_a_respelled_id_is_still_home_only(shared, key, case, form):
    method, path = key
    db = shared.db
    visitor = Caller(db, shared.visitor)
    ids = shared.a.ids
    respelled = {k: form.format(v) if isinstance(v, int) and k in PATH_ID_KEYS else v for k, v in ids.items()}
    url, _ = _request(case, path, respelled)
    _, kwargs = _request(case, path, ids)
    before = _snapshot(db)
    client = visitor.v2 if key in V2_KEYS else visitor.main
    r = client.request(method, url, follow_redirects=False, **kwargs)
    assert r.status_code == 404 or (r.status_code == 403 and sharing.HOME_ONLY_MESSAGE in r.text), \
        (url, r.status_code, r.text)
    assert _snapshot(db) == before


@pytest.mark.parametrize(("key", "case"), _shared_params())
def test_the_home_workspace_keeps_everything_with_sharing_on(shared, key, case):
    method, path = key
    r = _call(Caller(shared.db, shared.a.owner), method, path, case, shared.a.ids)
    assert r.status_code == case.status, f"{r.status_code} {r.text}"


@pytest.mark.parametrize(("key", "case"), _home_only_params())
def test_an_administrator_is_bound_by_the_viewed_workspace(shared, key, case):
    method, path = key
    db = shared.db
    admin = make_user(db, ["admin"], email="boss@example.com", name="Boss")
    caller = Caller(db, admin)
    assert caller.main.post("/api/frontend/session/workspace",
                            data={"workspace_id": str(OTHER_WORKSPACE_ID)}).status_code == 200
    before = _snapshot(db)
    r = _call(caller, method, path, case, shared.a.ids)
    assert r.status_code == 403 and sharing.HOME_ONLY_MESSAGE in r.text, (r.status_code, r.text)
    assert _snapshot(db) == before


# ---------------------------------------------------------------------------------------------------------------
# Membership kinds


def test_a_global_administrator_needs_no_membership(worlds):
    admin = make_user(worlds.db, ["admin"], email="boss@example.com", name="Boss")
    worlds.db.execute(delete(WorkspaceMember).where(WorkspaceMember.user_id == admin.id))
    worlds.db.commit()
    client = login_client(worlds.db, admin)
    ids = worlds.b.ids
    for path in (f"/api/frontend/matches/{ids['match']}", f"/clips/{ids['clip']}/file", f"/sets/{ids['set']}",
                 f"/groups/{ids['group']}", f"/videos/{ids['video']}/stream", f"/watch/{ids['room']}"):
        assert client.get(path, follow_redirects=False).status_code in (200, 303), path


def test_a_pending_membership_opens_nothing(worlds):
    membership = worlds.db.get(WorkspaceMember, (OTHER_WORKSPACE_ID, worlds.b.owner.id))
    membership.status = "pending"
    worlds.db.commit()
    client = login_client(worlds.db, worlds.b.owner)
    assert client.get(f"/api/frontend/matches/{worlds.b.ids['match']}").status_code == 404


def test_a_member_without_any_role_still_views(worlds):
    viewer = make_user(worlds.db, [], email="viewer@example.com", name="Widz")
    client = login_client(worlds.db, viewer)
    ids = worlds.a.ids
    for path in (f"/api/frontend/matches/{ids['match']}", f"/api/frontend/clips/{ids['clip']}",
                 f"/clips/{ids['clip']}/file", f"/sets/{ids['set']}"):
        assert client.get(path).status_code == 200, path
    assert client.get(f"/api/frontend/matches/{worlds.b.ids['match']}").status_code == 404


# ---------------------------------------------------------------------------------------------------------------
# Foreign ids next to an accessible parent, and ids read from raw forms


def test_a_foreign_set_cannot_be_chosen(worlds):
    client, url = Caller(worlds.db, worlds.a.owner).main, f"/clips/{worlds.a.ids['clip']}/sets"
    foreign = client.post(url, data={"set_id": str(worlds.b.ids["spare_set"])})
    absent = client.post(url, data={"set_id": str(MISSING)})
    assert (foreign.status_code, foreign.json()) == (absent.status_code, absent.json()) and foreign.status_code == 422
    assert client.post(url, data={"set_id": str(worlds.a.ids["spare_set"])}).status_code == 200


def test_a_foreign_group_cannot_be_pinned(worlds):
    client, url = Caller(worlds.db, worlds.a.owner).main, f"/sets/{worlds.a.ids['set']}/groups"
    foreign = client.post(url, data={"group_id": str(worlds.b.ids["spare_group"])})
    absent = client.post(url, data={"group_id": str(MISSING)})
    assert (foreign.status_code, foreign.json()) == (absent.status_code, absent.json()) and foreign.status_code == 422
    assert client.post(url, data={"group_id": str(worlds.a.ids["spare_group"])}).status_code == 200


def test_foreign_objects_already_linked_to_my_own_stay_hidden(worlds):
    """Such links can no longer be made; the lookups behind them must not follow old ones either."""
    db, mine, theirs = worlds.db, worlds.a.ids, worlds.b.ids
    db.add_all([TrainingSetClip(set_id=mine["set"], clip_id=theirs["clip"], position=2),
                TrainingSetGroup(set_id=mine["set"], group_id=theirs["spare_group"])])
    db.commit()
    client = Caller(db, worlds.a.owner).main
    base = f"/sets/{mine['set']}/clips/{theirs['clip']}"
    for method, url, body in (("GET", base, {}), ("GET", f"{base}/download", {}),
                              ("POST", f"{base}/note", {"note": "x"}), ("POST", f"{base}/move", {"direction": "up"}),
                              ("POST", f"{base}/remove", {}),
                              ("POST", f"/sets/{mine['set']}/groups/{theirs['spare_group']}/unpin", {})):
        assert client.request(method, url, data=body).status_code == 404, url


def test_a_child_cannot_be_reached_through_my_own_parent(worlds):
    mine, theirs = worlds.a.ids, worlds.b.ids
    client = Caller(worlds.db, worlds.a.owner).main
    for method, url in (
            ("POST", f"/clips/{mine['clip']}/comments/{theirs['clip_comment']}/delete"),
            ("POST", f"/matches/{mine['match']}/comments/{theirs['match_comment']}/delete"),
            ("POST", f"/clips/{mine['clip']}/ratings/{theirs['rating']}/delete"),
            ("GET", f"/matches/{mine['match']}/scoresheets/{theirs['scoresheet']}/file"),
            ("POST", f"/workspaces/{mine['workspace']}/invites/{theirs['invite']}/revoke"),
            ("POST", f"/workspaces/{mine['workspace']}/requests/{theirs['applicant']}/approve"),
            ("POST", f"/workspaces/{mine['workspace']}/requests/{theirs['applicant']}/reject")):
        assert client.request(method, url).status_code == 404, url
    described = client.get(f"/matches/{mine['match']}/describe", params={"clip": theirs["clip"]})
    assert described.json()["current"]["id"] != theirs["clip"]


def test_a_foreign_clip_cannot_be_added_to_a_self_assessment(worlds):
    client = Caller(worlds.db, worlds.a.owner).main
    url = f"/self-assessments/{worlds.a.ids['assessment']}/edit"
    foreign = client.post(url, data={"action": f"add:{worlds.b.ids['clip']}"})
    absent = client.post(url, data={"action": f"add:{MISSING}"})
    assert (foreign.status_code, foreign.json()) == (absent.status_code, absent.json()) and foreign.status_code == 422
    assert not worlds.db.scalars(select(SelfAssessmentClip)).all()


def test_the_export_without_filters_holds_only_my_workspaces(worlds):
    mine = Caller(worlds.db, worlds.a.owner).v2.get("/clips/export.zip")
    with zipfile.ZipFile(io.BytesIO(mine.content)) as archive:
        assert len([n for n in archive.namelist() if n.endswith(".mp4")]) == 2  # the match clip and the loose one


# ---------------------------------------------------------------------------------------------------------------
# New content made from a parent


def test_content_made_from_a_parent_lands_in_its_workspace(worlds):
    db, theirs = worlds.db, worlds.b
    client = Caller(db, theirs.owner).main
    db.execute(delete(SelfAssessment).where(SelfAssessment.match_id == theirs.ids["match"]))
    db.execute(delete(UploadSession).where(UploadSession.user_id == theirs.owner.id))
    db.commit()
    assessment = client.post(f"/matches/{theirs.ids['match']}/self-assessments").json()["id"]
    created = client.post("/uploads/", headers={
        **TUS, "Upload-Length": "10",
        "Upload-Metadata": tus_metadata(filename="c.mp4", match_id=theirs.ids["match"])})
    made = client.post(f"/clips/{theirs.ids['clip']}/sets", data={"new_name": "Nowy"}).json()["id"]
    db.expire_all()
    assert db.get(SelfAssessment, assessment).workspace_id == OTHER_WORKSPACE_ID
    assert db.get(UploadSession, created.headers["Location"].rsplit("/", 1)[-1]).workspace_id == OTHER_WORKSPACE_ID
    assert db.get(TrainingSet, made).workspace_id == OTHER_WORKSPACE_ID


def test_the_carrier_of_a_loose_clip_takes_the_workspace_of_its_upload(worlds, monkeypatch):
    from app import standalone, uploads
    from app import video as vid

    monkeypatch.setattr(vid, "ffmpeg_available", lambda: False)
    db, owner = worlds.db, worlds.b.owner
    details = standalone.Details("II liga", "crew", None, None, worlds.b.ids["category"], None, "")
    db.execute(delete(UploadSession).where(UploadSession.user_id == owner.id))
    db.commit()
    up = uploads.create_session(db, owner, None, 3, "d.mp4", "", "full", details)
    up.workspace_id = OTHER_WORKSPACE_ID
    with storage.open_write(uploads.part_key(up.id)) as fh:
        fh.write(b"abc")
    up.offset_bytes = 3
    db.commit()
    video = uploads.finish(db, up)
    assert db.get(Match, db.get(Video, video.id).match_id).workspace_id == OTHER_WORKSPACE_ID


# ---------------------------------------------------------------------------------------------------------------
# Watch room socket and public links


def _connect(client, room: str):
    return client.websocket_connect(f"/ws/watch/{room}", headers={"origin": ORIGIN})


def test_the_socket_hides_a_foreign_room(worlds):
    room = worlds.b.ids["room"]
    with pytest.raises(WebSocketDisconnect) as closed:
        with _connect(login_client(worlds.db, worlds.a.owner), room) as ws:
            ws.receive_json()
    assert closed.value.code == watch.CLOSE_GONE
    with _connect(login_client(worlds.db, worlds.b.owner), room) as ws:
        assert ws.receive_json()["type"] == "welcome"


def test_the_socket_closes_when_the_membership_ends(worlds, monkeypatch):
    monkeypatch.setattr(watch, "SESSION_RECHECK_SECONDS", 0.05)
    with _connect(login_client(worlds.db, worlds.b.owner), worlds.b.ids["room"]) as ws:
        assert ws.receive_json()["type"] == "welcome"
        join(worlds.db, worlds.b.owner, DEFAULT_WORKSPACE_ID)
        with pytest.raises(WebSocketDisconnect) as closed:
            # A receive with nothing to read blocks for good, so every turn sends something to read.
            for _ in range(100):
                time.sleep(0.02)
                watch.notify_markers_changed(worlds.b.ids["video"])
                ws.receive_json()
    assert closed.value.code == watch.CLOSE_FORBIDDEN


def test_public_links_need_neither_login_nor_membership(worlds):
    db, theirs = worlds.db, worlds.b
    _, code = share.create_link(db, theirs.owner, [str(theirs.ids["clip"])], str(config.SHARE_DAYS[0]))
    _, recording = share.create_video_link(db, theirs.owner, db.get(Video, theirs.ids["video"]),
                                           str(config.SHARE_DAYS[0]))
    db.execute(delete(WorkspaceMember).where(WorkspaceMember.user_id == theirs.owner.id))
    db.commit()
    anon = TestClient(app)
    for path in (f"/s/{code}", f"/s/{code}/clips/1/file", f"/s/{recording}", f"/s/{recording}/video/file"):
        assert anon.get(path).status_code == 200, path
