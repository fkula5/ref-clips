"""Ratings, comments, sheets and self-assessments stay inside their workspace, whatever match they hang on.

The app only creates them in the workspace of the match, so the foreign rows here are inserted by hand: rows of
workspace B on a match of workspace A, each carrying a marker that must never show up while A (or B, where the
match does not show) is viewed.
"""
from __future__ import annotations

import io
import zipfile
from datetime import date, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import func, select

from app import archive, config, digest, feedback, notify, self_assessment_pdf, sharing, workspaces
from app.models import (DEFAULT_WORKSPACE_ID as A, Clip, Comment, GroupMember, Notification, Rating, SelfAssessment,
                        SelfAssessmentClip, Sheet, SheetCell, SheetColumn, SheetRow, TrainingGroup, TrainingSet,
                        TrainingSetClip, Workspace)
from app.storage import storage
from app.timeutil import utcnow
from tests.conftest import login_client
from tests.helpers import join, make_match, make_ready_video, make_user, mark_periods, tus_create
from tests.test_workspace_isolation import ROUTES, Caller

B = 2
MARK = "ZNACZNIK"  # on every row of B that hangs on the match of A
LOOSE = "OSOBNY"  # B's self-assessment without a match: it shows in B, never in A
OWN = "WLASNY"  # on rows of A
NAME = "Obcy Autor"  # a member of B alone; a name is not a row, so the directories of people may list it
DIRECTORIES = {"/admin/users", "/clips/new", "/matches/new", f"/workspaces/{A}"}


@pytest.fixture()
def w(db, monkeypatch, mailbox):
    monkeypatch.setattr(self_assessment_pdf, "render_pdf", lambda sa: self_assessment_pdf.render_html(sa).encode())
    db.add(Workspace(id=B, name="RC", self_assessment_form=True))
    db.commit()

    def user(key, roles, *spaces, name=None):
        found = make_user(db, roles, email=f"{key}@example.com", name=name or key.title())
        join(db, found, *spaces)
        return found

    admin = user("admin", ("admin", "coach", "referee"), A)
    coach = user("coach", ("coach", "referee"), A, B)
    ref = user("ref", ("referee",), A, B)
    lurker = user("lurker", ("coach",), A, B)  # commented in B only
    author = user("author", ("coach", "referee"), B, name=NAME)

    match = make_match(db, officials=(("CC", ref), ("U1", coach)), created_by=coach)
    video = mark_periods(db, make_ready_video(db, match))
    long_ago = utcnow() - timedelta(hours=1)
    clip = Clip(match_id=match.id, video_id=video.id, author_id=ref.id, official_id=match.official("CC").id,
                time_sec=170, created_at=long_ago, described_at=long_ago, described_by_id=ref.id)
    db.add(clip)
    db.commit()
    clip.clip_path, clip.clip_version, clip.status = f"clips/{clip.id}_v1.mp4", 1, "cut"
    with storage.open_write(clip.clip_path) as fh:
        fh.write(b"clip")

    group = TrainingGroup(name="Grupa", workspace_id=A)
    group.members = [GroupMember(user_id=coach.id, role="coach"), GroupMember(user_id=ref.id, role="referee")]
    training_set = TrainingSet(name="Zestaw", workspace_id=A)
    training_set.items.append(TrainingSetClip(clip_id=clip.id, position=1))
    db.add_all([group, training_set])

    own_rating = Rating(clip_id=clip.id, coach_id=coach.id, verdict="correct", comment=f"{OWN} ocena", workspace_id=A)
    own_comment = Comment(clip_id=clip.id, author_id=ref.id, body=f"{OWN} klip", workspace_id=A)
    own_match_comment = Comment(match_id=match.id, author_id=ref.id, body=f"{OWN} mecz", workspace_id=A)

    ratings = [Rating(clip_id=clip.id, coach_id=who.id, verdict=verdict, comment=f"{MARK} ocena", workspace_id=B)
               for who, verdict in ((author, "debatable"), (coach, "incorrect"))]
    comments = [Comment(author_id=who.id, body=f"{MARK} komentarz", workspace_id=B, **target)
                for who in (author, coach, lurker) for target in ({"clip_id": clip.id}, {"match_id": match.id})]
    published = _sheet(match, author, "published")
    draft_sheet = _sheet(match, coach, "draft")
    submitted = _assessment(match.id, ref, "submitted", clip)
    draft = _assessment(match.id, coach, "draft", clip)
    loose = SelfAssessment(match_id=None, user_id=ref.id, workspace_id=B, status="submitted", submitted_at=utcnow(),
                           league=f"{LOOSE} liga", home_team=f"{LOOSE} dom", match_date=date(2026, 10, 1))
    db.add_all([own_rating, own_comment, own_match_comment, *ratings, *comments, published, draft_sheet, submitted,
                draft, loose])
    db.commit()

    for recipient in (admin, coach, ref):
        for kind, target in (("rating", {"clip_id": clip.id}), ("clip_comment", {"clip_id": clip.id}),
                             ("match_comment", {}), ("sheet_published", {"sheet_id": published.id}),
                             ("self_assessment", {"self_assessment_id": submitted.id})):
            db.add(Notification(recipient_id=recipient.id, kind=kind, actor_id=author.id, match_id=match.id,
                                context_workspace_id=B, **target))
    db.commit()

    return SimpleNamespace(
        db=db, outbox=mailbox, admin=admin, coach=coach, ref=ref, lurker=lurker, author=author, match=match,
        video=video, clip=clip, group=group, training_set=training_set, own_rating=own_rating,
        own_comment=own_comment, own_match_comment=own_match_comment, ratings=ratings, comments=comments,
        published=published, draft_sheet=draft_sheet, submitted=submitted, draft=draft, loose=loose)


@pytest.fixture(params=[False, True], ids=["unshared", "shared"])
def either(w, request, monkeypatch):
    """The rules of rows hold with shared matches off and on."""
    monkeypatch.setattr(config, "SHARED_MATCHES", request.param)
    return w


@pytest.fixture()
def shared(w, monkeypatch):
    """The crew of the match of A belongs to B too, so with the switch on the match shows in both."""
    monkeypatch.setattr(config, "SHARED_MATCHES", True)
    return w


def _sheet(match, coach, status) -> Sheet:
    sheet = Sheet(match_id=match.id, coach_id=coach.id, workspace_id=B, status=status, result=f"{MARK} 1:0",
                  difficulty="normalny", crew_note=f"{MARK} para",
                  published_at=utcnow() if status == "published" else None)
    column = SheetColumn(position=0, function="CC", official_name=f"{MARK} sędzia", overall=f"{MARK} ogólna",
                         recommendation=f"{MARK} rada")
    row = SheetRow(position=0, name=f"{MARK} element")
    sheet.columns, sheet.rows = [column], [row]
    row.cells = []
    return sheet


def _assessment(match_id, user, status, clip) -> SelfAssessment:
    sa = SelfAssessment(match_id=match_id, user_id=user.id, workspace_id=B, status=status,
                        submitted_at=utcnow() if status == "submitted" else None,
                        opinion=f"{MARK} opinia", good=f"{MARK} dobre", bad=f"{MARK} złe")
    sa.rows = [SelfAssessmentClip(clip_id=clip.id, position=0, description=f"{MARK} opis",
                                  name_label=f"{MARK} nazwa", time_label=f"{MARK} czas")]
    return sa


def client_for(w, user, workspace_id=A) -> Caller:
    caller = Caller(w.db, user)
    select_workspace(caller.main, workspace_id)
    return caller


def select_workspace(client, workspace_id) -> None:
    r = client.post("/api/frontend/session/workspace", data={"workspace_id": str(workspace_id)})
    assert r.status_code == 200, r.text


def readable(response) -> str:
    """The body as text, with the members of a ZIP unpacked."""
    if response.content[:2] != b"PK":
        return response.content.decode("utf-8", "replace")
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive_file:
        return "\n".join(f"{name}\n{archive_file.read(name).decode('utf-8', 'replace')}"
                         for name in archive_file.namelist())


# Reached without a session, by a secret in the address; none of them reads an org-owned row.
PUBLIC_PREFIXES = ("/s/", "/set-password/", "/unsubscribe/", "/join/", "/register/")
EXTRA_QUERIES = {
    "/api/frontend/clips": ["rating=any", "rating=incorrect", "rating=debatable", "rating=none", "person=team"],
    "/api/frontend/matches/{match_id}": ["rating=any", "rating=incorrect", "rating=none"],
    "/api/frontend/clips/{clip_id}": ["rating=debatable"],
    "/clips/export.zip": ["match_id={match_id}", "ids={clip_id}"],
    "/clips/{clip_id}/comments": ["before=999999"],
    "/matches/{match_id}/comments": ["before=999999"],
    "/referees/{user_id}": ["range=all"],
}


def every_get(w) -> list[str]:
    """Every GET address of the application, filled with the ids of the match of A and of the rows of B on it."""
    ids = {
        "match_id": [w.match.id], "clip_id": [w.clip.id], "video_id": [w.video.id], "group_id": [w.group.id],
        "set_id": [w.training_set.id], "user_id": [w.ref.id, w.coach.id], "workspace_id": [A],
        "sheet_id": [w.published.id, w.draft_sheet.id],
        "self_assessment_id": [w.submitted.id, w.draft.id, w.loose.id],
        # No such files or rooms in this world; the routes read no org-owned rows.
        "scoresheet_id": [1], "room_id": ["x"], "upload_id": ["x"],
    }
    found = []
    for method, path in ROUTES:
        if method != "GET" or path.startswith(PUBLIC_PREFIXES) or path == "/health":
            continue
        names = [part[1:-1].split(":")[0] for part in path.split("/") if part.startswith("{")]
        assert all(name in ids for name in names), f"teach the scan about {path}"
        urls = [path]
        for name in names:
            urls = [url.replace("{" + name + "}", str(value)) for url in urls for value in ids[name]]
        queries = [q.format(match_id=w.match.id, clip_id=w.clip.id) for q in EXTRA_QUERIES.get(path, [])]
        found += urls + [f"{url}?{query}" for url in urls for query in queries]
    return found


def scan(w, caller) -> dict[str, str]:
    bodies = {}
    for url in every_get(w):
        client = caller.v2 if url.startswith("/clips/export.zip") else caller.main
        if client is caller.v2:
            client.cookies.update(caller.main.cookies)
        response = client.get(url, headers={"Accept": "application/json"}, follow_redirects=False)
        assert response.status_code < 500, (url, response.status_code)
        bodies[url] = readable(response)
    return bodies


def leaked(bodies: dict[str, str], *markers: str) -> dict[str, str]:
    return {url: body[:400] for url, body in bodies.items() if any(marker in body for marker in markers)}


@pytest.mark.parametrize("who", ["admin", "coach", "ref"])
def test_no_get_response_shows_rows_of_another_workspace(either, who):
    w = either
    bodies = scan(w, client_for(w, getattr(w, who)))
    assert not leaked(bodies, MARK, LOOSE)
    # Notifications list every membership's events; with the match shared, those of B on it are among them.
    assert set(leaked(bodies, NAME)) <= DIRECTORIES | ({"/notifications"} if config.SHARED_MATCHES else set())
    # The scan does reach the places that show such rows.
    assert {f"/api/frontend/clips/{w.clip.id}", f"/clips/{w.clip.id}/comments",
            f"/matches/{w.match.id}/comments", f"/referees/{w.ref.id}",
            f"/clips/export.zip?ids={w.clip.id}"} <= set(leaked(bodies, OWN))


@pytest.mark.parametrize("who", ["admin", "coach", "ref"])
def test_viewing_the_other_workspace_shows_nothing_of_the_match_there(w, who):
    """The match shows only in A, so under B neither A's rows nor B's rows on it appear."""
    bodies = scan(w, client_for(w, getattr(w, who), B))
    assert not leaked(bodies, MARK, OWN)
    assert set(leaked(bodies, NAME)) <= DIRECTORIES
    if who != "admin":  # B's own self-assessment without a match does show there
        assert leaked(bodies, LOOSE)


def test_counts_filters_and_offers_see_only_the_viewed_rows(either):
    w = either
    coach = client_for(w, w.coach).main
    item, = coach.get("/api/frontend/clips").json()["items"]
    assert (item["comments"], item["ratings"]) == (1, 1)
    for verdict, found in (("correct", 1), ("incorrect", 0), ("debatable", 0), ("any", 1), ("none", 0)):
        assert coach.get("/api/frontend/clips", params={"rating": verdict}).json()["total"] == found, verdict
    profile = coach.get(f"/referees/{w.ref.id}", params={"range": "all"}).json()
    assert profile["total"]["verdicts"] == {"correct": 1, "incorrect": 0, "debatable": 0}
    documents = coach.get(f"/api/frontend/matches/{w.match.id}").json()["documents"]
    assert documents["sheets"] == [] and documents["assessments"] == []
    assert documents["can_start_sheet"] and documents["can_start_assessment"]
    listing = coach.get("/self-assessments").json()
    assert listing["submitted"] == [] and listing["mine"] == []


def test_the_review_queue_ignores_a_rating_made_elsewhere(either):
    w = either
    coach = client_for(w, w.coach).main
    assert coach.get(f"/groups/{w.group.id}").json()["review_count"] == 0  # rated in A
    w.db.delete(w.own_rating)
    w.db.commit()
    assert coach.get(f"/groups/{w.group.id}").json()["review_count"] == 1  # the rating in B does not count
    assert [i["id"] for i in coach.get(f"/groups/{w.group.id}/review").json()["items"]] == [w.clip.id]


def test_usage_of_a_sheet_element_counts_only_the_viewed_sheets(w):
    from app.models import SheetElement

    element = w.db.scalar(select(SheetElement).order_by(SheetElement.id))
    w.published.rows[0].element_id = element.id
    w.db.commit()
    admin = client_for(w, w.admin).main
    row = next(i for i in admin.get("/admin/sheet-elements").json()["items"] if i["id"] == element.id)
    assert row["used"] == 0 and row["used_elsewhere"]


# ---------------------------------------------------------------------------------------------------------------
# Notifications and e-mail

def test_notifications_of_rows_elsewhere_on_the_match_do_not_show(w):
    for who in (w.admin, w.coach, w.ref):
        client = client_for(w, who).main
        page = client.get("/notifications").json()
        assert page["items"] == [] and page["unread"] == 0
        assert client.get("/notifications/bell").json() == {"unread": 0}
        note = w.db.scalar(select(Notification.id).where(Notification.recipient_id == who.id).limit(1))
        assert client.post(f"/notifications/{note}/open").status_code == 404
        assert client.post("/notifications/read-all").status_code == 204
    assert w.db.scalar(select(func.count()).select_from(Notification).where(Notification.read_at.is_not(None))) == 0


def test_looking_at_the_match_reads_only_what_happened_in_the_viewed_workspace(either):
    w = either
    own = Notification(recipient_id=w.coach.id, kind="clip_comment", actor_id=w.ref.id, match_id=w.match.id,
                       clip_id=w.clip.id, context_workspace_id=A)
    w.db.add(own)
    w.db.commit()
    assert client_for(w, w.coach).main.get(f"/api/frontend/clips/{w.clip.id}").status_code == 200
    w.db.expire_all()
    read = w.db.scalars(select(Notification.id).where(Notification.read_at.is_not(None))).all()
    assert read == [own.id]


def test_the_digest_says_nothing_about_rows_of_another_workspace(w):
    db = w.db
    # Announced in A, but the comment itself is gone: the one by the same author at the same moment in B must not
    # be quoted instead.
    now = utcnow().replace(microsecond=0)
    for comment in w.comments:
        comment.created_at = now
    db.add(Notification(recipient_id=w.ref.id, kind="clip_comment", actor_id=w.coach.id, match_id=w.match.id,
                        clip_id=w.clip.id, context_workspace_id=A, created_at=now))
    db.commit()
    for who in (w.admin, w.coach, w.ref):
        found = digest.collect(db, who, None, now - timedelta(hours=1), now + timedelta(hours=1), "https://x.pl")
        message = digest.build_message(who, found, "https://x.pl", "token")
        bodies = "".join(part.get_content() for part in message.walk() if not part.is_multipart())
        assert MARK not in bodies and MARK not in repr(found.sections), who.name
    assert "1 komentarz" in repr(digest.collect(db, w.ref, None, now - timedelta(hours=1),
                                                now + timedelta(hours=1), "https://x.pl").sections)


def test_only_participants_of_the_same_workspace_are_notified(either):
    w = either
    db = w.db
    db.query(Notification).delete()
    comment = feedback.create_comment(db, w.ref.id, "x", workspace_id=A, clip_id=w.clip.id)
    feedback.create_comment(db, w.ref.id, "x", workspace_id=A, match_id=w.match.id)
    feedback.edit_rating(db, w.own_rating, "incorrect", "", w.admin.id)
    db.commit()
    told = set(db.scalars(select(Notification.recipient_id)))
    assert told == {w.coach.id, w.ref.id}
    assert w.lurker.id not in notify._commenters(db, Comment.clip_id == comment.clip_id, A)


# ---------------------------------------------------------------------------------------------------------------
# Writes

def _state(w) -> list:
    w.db.expire_all()
    rows = []
    for model in (Rating, Comment, Sheet, SelfAssessment, SheetColumn, SheetRow, SheetCell, SelfAssessmentClip):
        table = model.__table__
        rows.append(sorted(tuple(map(str, row)) for row in w.db.execute(select(table))))
    return rows


def _by_id_writes(w) -> list[tuple[str, dict]]:
    clip, match = w.clip.id, w.match.id
    found = []
    for rating in w.ratings:
        found += [(f"/clips/{clip}/ratings/{rating.id}/edit", {"verdict": "correct", "comment": "x"}),
                  (f"/clips/{clip}/ratings/{rating.id}/delete", {})]
    for comment in w.comments:
        base = f"/clips/{clip}" if comment.clip_id else f"/matches/{match}"
        found += [(f"{base}/comments/{comment.id}/edit", {"body": "x"}), (f"{base}/comments/{comment.id}/delete", {})]
    for sheet in (w.published, w.draft_sheet):
        found += [(f"/sheets/{sheet.id}/edit", {"action": "save", "result": "x", "difficulty": "normalny"}),
                  (f"/sheets/{sheet.id}/delete", {})]
    for sa in (w.submitted, w.draft, w.loose):
        found += [(f"/self-assessments/{sa.id}/{verb}", {"opinion": "x"}) for verb in ("edit", "delete", "reopen")]
    return found


@pytest.mark.parametrize("who", ["admin", "coach", "ref"])
def test_rows_of_another_workspace_cannot_be_changed_by_id(either, who):
    w = either
    client = client_for(w, getattr(w, who)).main
    before = _state(w)
    for url, body in _by_id_writes(w):
        assert client.post(url, data=body).status_code == 404, url
    assert _state(w) == before


def test_under_the_other_workspace_nothing_about_the_match_can_be_written(w):
    """The match does not show in B, so neither its B rows nor new ones are reachable."""
    client = client_for(w, w.coach, B).main
    before = _state(w)
    for url, body in _by_id_writes(w):
        if f"/self-assessments/{w.loose.id}/" in url:
            continue
        assert client.post(url, data=body).status_code == 404, url
    for url, body in _creations(w):
        assert client.post(url, data=body).status_code == 409, url
    assert _state(w) == before


def _creations(w) -> list[tuple[str, dict]]:
    return [(f"/clips/{w.clip.id}/rating", {"verdict": "debatable"}),
            (f"/clips/{w.clip.id}/comments", {"body": "nowy"}),
            (f"/matches/{w.match.id}/comments", {"body": "nowy"}),
            (f"/matches/{w.match.id}/sheets", {}),
            (f"/matches/{w.match.id}/self-assessments", {})]


def test_a_row_elsewhere_is_not_taken_for_the_own_one_when_writing(either):
    w = either
    client = client_for(w, w.coach).main
    w.db.delete(w.own_rating)
    w.db.commit()
    b_sheet, b_draft = w.draft_sheet.id, w.draft.id
    for url, body in _creations(w):
        assert client.post(url, data=body).status_code in (200, 204), url
    db = w.db
    db.expire_all()
    ratings = db.scalars(select(Rating).where(Rating.coach_id == w.coach.id).order_by(Rating.workspace_id)).all()
    assert [(r.workspace_id, r.verdict) for r in ratings] == [(A, "debatable"), (B, "incorrect")]
    sheet = db.scalar(select(Sheet).where(Sheet.coach_id == w.coach.id, Sheet.workspace_id == A))
    assessment = db.scalar(select(SelfAssessment).where(SelfAssessment.user_id == w.coach.id,
                                                        SelfAssessment.workspace_id == A))
    assert sheet.id != b_sheet and assessment.id != b_draft
    assert db.scalar(select(func.count()).select_from(Comment).where(Comment.body == "nowy",
                                                                     Comment.workspace_id == A)) == 2


def test_a_foreign_row_blocks_deleting_the_match(w):
    """Deleting takes the rows of every workspace with it, so the protection of published and submitted ones does
    not depend on who looks.
    """
    creator = client_for(w, w.coach).main
    assert creator.get(f"/api/frontend/matches/{w.match.id}").json()["can_delete"] is False
    assert creator.post(f"/matches/{w.match.id}/delete").status_code == 403


# ---------------------------------------------------------------------------------------------------------------
# A tab that shows another workspace than the session has selected

# The routes that write ratings, comments, sheets and self-assessments, and the row of A each is tried on.
ORG_WRITES = {
    "/clips/{clip_id}/rating": {"verdict": "debatable"},
    "/clips/{clip_id}/ratings/{rating_id}/edit": {"verdict": "debatable"},
    "/clips/{clip_id}/ratings/{rating_id}/delete": {},
    "/clips/{clip_id}/comments": {"body": "x"},
    "/clips/{clip_id}/comments/{comment_id}/edit": {"body": "x"},
    "/clips/{clip_id}/comments/{comment_id}/delete": {},
    "/matches/{match_id}/comments": {"body": "x"},
    "/matches/{match_id}/comments/{comment_id}/edit": {"body": "x"},
    "/matches/{match_id}/comments/{comment_id}/delete": {},
    "/matches/{match_id}/sheets": {},
    "/sheets/{sheet_id}/edit": {"action": "save"},
    "/sheets/{sheet_id}/delete": {},
    "/matches/{match_id}/self-assessments": {},
    "/self-assessments/new": {},
    "/self-assessments/{self_assessment_id}/edit": {"action": "save", "opinion": "x"},
    "/self-assessments/{self_assessment_id}/delete": {},
    "/self-assessments/{self_assessment_id}/reopen": {},
}


def test_the_list_of_org_writes_is_complete():
    found = {path for method, path in ROUTES if method not in ("GET", "HEAD", "OPTIONS", "WS")
             and any(word in path for word in ("rating", "comments", "/sheets", "self-assessments"))}
    assert found == set(ORG_WRITES)


def _own_url(w, path, sheet, assessment) -> str:
    comment = w.own_match_comment if path.startswith("/matches") else w.own_comment
    return path.format(clip_id=w.clip.id, match_id=w.match.id, rating_id=w.own_rating.id, comment_id=comment.id,
                       sheet_id=sheet, self_assessment_id=assessment)


@pytest.mark.parametrize("shown", [str(B), None, "", "nonsense"], ids=["stale", "missing", "empty", "garbage"])
def test_a_write_from_a_tab_showing_something_else_is_refused(either, shown):
    w = either
    sheet = Sheet(match_id=w.match.id, coach_id=w.admin.id, workspace_id=A)
    sa = SelfAssessment(match_id=w.match.id, user_id=w.admin.id, workspace_id=A)
    w.db.add_all([sheet, sa])
    w.db.commit()
    client = client_for(w, w.admin).main
    client.event_hooks = {}  # no automatic header
    if shown is not None:
        client.headers["X-Workspace"] = shown
    before = _state(w)
    for path, body in ORG_WRITES.items():
        r = client.post(_own_url(w, path, sheet.id, sa.id), data=body)
        assert (r.status_code, r.json()["detail"]) == (409, workspaces.STALE_TAB_MESSAGE), path
    assert _state(w) == before
    # Reading does not depend on what the tab says.
    assert client.get(f"/api/frontend/clips/{w.clip.id}").status_code == 200
    assert client.get(f"/sheets/{sheet.id}").status_code == 200


def test_the_tab_left_behind_cannot_write_until_it_shows_the_selection_again(w):
    client = login_client(w.db, w.coach)
    client.event_hooks = {}
    select_workspace(client, A)
    tab = {"X-Workspace": str(A)}
    url = f"/clips/{w.clip.id}/comments"
    assert client.post(url, data={"body": "pierwszy"}, headers=tab).status_code == 204
    select_workspace(client, B)  # in another tab
    assert client.post(url, data={"body": "drugi"}, headers=tab).status_code == 409
    assert client.post("/self-assessments/new", headers=tab).status_code == 409
    select_workspace(client, A)
    assert client.post(url, data={"body": "trzeci"}, headers=tab).status_code == 204
    assert set(w.db.scalars(select(Comment.body).where(Comment.author_id == w.coach.id,
                                                       Comment.workspace_id == A))) == {"pierwszy", "trzeci"}


def test_uploads_and_personal_settings_need_no_workspace_header(w):
    client = login_client(w.db, w.coach)
    client.event_hooks = {}
    assert tus_create(client, w.match.id, 10).status_code == 201
    assert client.post("/notifications/read-all").status_code == 204


# ---------------------------------------------------------------------------------------------------------------
# Archive: an org-owned row follows its own workspace

def _changes(w, rows) -> list:
    rating, comment, sheet, sa = rows
    return [
        lambda: setattr(rating, "comment", "zmiana"), lambda: w.db.delete(comment),
        lambda: setattr(sheet.columns[0], "overall", "zmiana"), lambda: setattr(sheet.rows[0], "name", "zmiana"),
        lambda: setattr(sa.rows[0], "description", "zmiana"), lambda: setattr(sa, "good", "zmiana"),
        lambda: w.db.add(Comment(clip_id=w.clip.id, author_id=w.ref.id, body="x", workspace_id=rating.workspace_id)),
    ]


def _refused(w, change) -> bool:
    try:
        change()
        w.db.flush()
    except archive.ArchivedError:
        return True
    finally:
        w.db.rollback()
    return False


def _rows_of(w, workspace_id):
    if workspace_id == B:
        return w.ratings[0], w.comments[0], w.published, w.submitted
    sheet = _sheet(w.match, w.admin, "draft")
    sa = _assessment(w.match.id, w.admin, "draft", w.clip)
    sheet.workspace_id = sa.workspace_id = A
    w.db.add_all([sheet, sa])
    w.db.commit()
    return w.own_rating, w.own_comment, sheet, sa


@pytest.mark.parametrize("archived", [B, A], ids=["the row's workspace", "the match's workspace"])
def test_an_archive_freezes_its_own_rows_and_no_others(either, archived):
    w = either
    rows = {A: _rows_of(w, A), B: _rows_of(w, B)}
    w.db.get(Workspace, archived).archived_at = utcnow()
    w.db.commit()
    live = A if archived == B else B
    for change in _changes(w, rows[archived]):
        assert _refused(w, change)
    for change in _changes(w, rows[live]):
        assert not _refused(w, change)


def test_requests_on_an_archived_match_are_refused_and_rows_of_an_archived_workspace_stay_hidden(w):
    client = client_for(w, w.coach).main
    w.db.get(Workspace, B).archived_at = utcnow()
    w.db.commit()
    url = f"/clips/{w.clip.id}/ratings/{w.ratings[1].id}/delete"
    assert client.post(url).status_code == 404  # not "archived", which would say that the row exists
    w.db.get(Workspace, B).archived_at = None
    w.db.get(Workspace, A).archived_at = utcnow()
    w.db.commit()
    select_workspace(client, A)
    assert client.post(url).json()["detail"] == archive.MESSAGE
    assert client.post(f"/clips/{w.clip.id}/comments", data={"body": "x"}).json()["detail"] == archive.MESSAGE


# ---------------------------------------------------------------------------------------------------------------
# Shared matches (switch on): the match of A shows in B too


@pytest.mark.parametrize("who", ["admin", "coach", "ref"])
def test_a_shared_match_shows_each_workspace_its_own_rows(shared, who):
    bodies = scan(shared, client_for(shared, getattr(shared, who), B))
    assert not leaked(bodies, OWN)
    if who != "admin":  # the administrator holds no rows there and has their own view of drafts
        assert {f"/api/frontend/clips/{shared.clip.id}", f"/clips/{shared.clip.id}/comments",
                f"/matches/{shared.match.id}/comments", f"/referees/{shared.ref.id}",
                f"/clips/export.zip?ids={shared.clip.id}"} <= set(leaked(bodies, MARK))
    for url in (f"/api/frontend/matches/{shared.match.id}", f"/api/frontend/clips/{shared.clip.id}"):
        assert '"shared":true' in bodies[url], url


def test_writes_from_the_other_workspace_are_its_own_rows(shared):
    w, db = shared, shared.db
    client = client_for(w, w.coach, B).main
    for url, body in _creations(w):
        assert client.post(url, data=body).status_code in (200, 204), url
    db.expire_all()
    ratings = db.scalars(select(Rating).where(Rating.coach_id == w.coach.id).order_by(Rating.workspace_id)).all()
    assert [(r.workspace_id, r.verdict) for r in ratings] == [(A, "correct"), (B, "debatable")]
    assert db.scalar(select(func.count()).select_from(Comment).where(Comment.body == "nowy",
                                                                     Comment.workspace_id == B)) == 2
    for model, user_column in ((Sheet, Sheet.coach_id), (SelfAssessment, SelfAssessment.user_id)):
        rows = db.scalars(select(model).where(user_column == w.coach.id, model.match_id == w.match.id)).all()
        assert [r.workspace_id for r in rows] == [B]
    # Its own rows are edited there too; those of the home workspace do not exist there.
    assert client.post(f"/clips/{w.clip.id}/ratings/{ratings[1].id}/edit",
                       data={"verdict": "correct"}).status_code == 204
    for url in (f"/clips/{w.clip.id}/ratings/{w.own_rating.id}/delete",
                f"/clips/{w.clip.id}/comments/{w.own_comment.id}/delete",
                f"/matches/{w.match.id}/comments/{w.own_match_comment.id}/delete"):
        assert client.post(url).status_code == 404, url


def test_notifications_of_the_other_workspace_open_there(shared):
    w = shared
    client = client_for(w, w.coach).main  # looking at A
    assert len(client.get("/notifications").json()["items"]) == 5
    assert client.get("/notifications/bell").json() == {"unread": 5}
    note = w.db.scalar(select(Notification).where(Notification.recipient_id == w.coach.id,
                                                  Notification.kind == "clip_comment"))
    opened = client.post(f"/notifications/{note.id}/open").json()
    assert opened == {"target": f"/clips/{w.clip.id}#komentarze", "workspace_id": B}
    assert client.get("/api/frontend/session").json()["user"]["workspace"]["id"] == B


def test_the_digest_follows_the_workspace_of_the_event(shared):
    w, now = shared, utcnow()
    found = digest.collect(w.db, w.ref, None, now - timedelta(hours=1), now + timedelta(hours=1), "https://x.pl")
    text = repr(found.sections)
    assert MARK in text and f"?organization={B}#komentarze" in text
    assert OWN not in text


@pytest.mark.parametrize("archived", [B, A], ids=["the sharing workspace", "the home workspace"])
def test_archiving_either_side_of_a_shared_match(shared, archived):
    w, db = shared, shared.db
    db.get(Workspace, archived).archived_at = utcnow()
    db.commit()
    client = client_for(w, w.coach).main

    def write(workspace_id):
        select_workspace(client, workspace_id)
        return [client.post(url, data=body) for url, body in _creations(w)]

    if archived == B:
        assert all(r.status_code in (200, 204) for r in write(A))
        assert [r.json()["detail"] for r in write(B)] == [archive.MESSAGE] * 5
        select_workspace(client, A)
        detail = client.get(f"/api/frontend/matches/{w.match.id}").json()
        assert detail["can_edit"] and not detail["can_delete"]
        # Deleting would take B's rows along.
        for url in (f"/matches/{w.match.id}/delete", f"/videos/{w.video.id}/delete", f"/clips/{w.clip.id}/delete"):
            assert client.post(url).status_code == 403, url
        db.expire_all()
        assert db.get(Clip, w.clip.id) is not None
    else:
        assert [r.json()["detail"] for r in write(A)] == [archive.MESSAGE] * 5
        assert all(r.status_code in (200, 204) for r in write(B))
        detail = client.get(f"/api/frontend/matches/{w.match.id}").json()
        assert detail["can_comment"] and detail["documents"]["sheets"] and not detail["can_edit"]
        clip = client.get(f"/api/frontend/clips/{w.clip.id}").json()
        assert clip["can_rate"] and clip["can_comment"]
        comment = next(c for c in clip["comments"] if c["can_edit"])
        assert client.post(f"/clips/{w.clip.id}/comments/{comment['id']}/edit",
                           data={"body": "poprawka"}).status_code == 204
        older = client.get(f"/clips/{w.clip.id}/comments", params={"before": 999999}).json()
        assert any(item["can_edit"] for item in older["items"])
        # The content itself is the home workspace's.
        assert client.post(f"/matches/{w.match.id}/delete").json()["detail"] == sharing.HOME_ONLY_MESSAGE
