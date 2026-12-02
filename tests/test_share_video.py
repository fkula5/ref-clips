import logging
import re
from datetime import timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app import audit, config, logfilter, permissions, share
from app.models import Clip, Comment, ShareLink, Video
from app.storage import storage
from app.timeutil import local, utcnow
from tests.helpers import make_match, make_ready_video
from tests.test_audit import events

CONTENT = bytes(range(256)) * 16
SECRETS = ["Kowalski", "Żółć", "SEKRET-ETYKIETA", "SEKRET-OPIS", "SEKRET-KOMENTARZ", "Sędzia Obsada", "Trener Jan",
           "Sędzia Autor", "mecz_oryginalny"]


@pytest.fixture()
def world(db, make_client):
    coach_client, coach = make_client("coach", name="Trener Jan")
    author_client, author = make_client("referee", name="Sędzia Autor")  # added the match, not in the crew
    crew_client, crew = make_client("referee", name="Sędzia Obsada")
    other_client, _ = make_client("referee", name="Sędzia Obcy")
    other_coach_client, _ = make_client("coach", name="Inny Trener")
    admin_client, _ = make_client("admin", name="Admin Główny")
    plain_client, _ = make_client()
    match = make_match(db, officials=(("CC", crew), ("U1", "Kasia Żółć"), ("U2", "Filip Kowalski")),
                       created_by=author)
    video = make_ready_video(db, match, content=CONTENT)
    video.label, video.original_filename = "SEKRET-ETYKIETA", "mecz_oryginalny.mov"
    db.commit()
    return SimpleNamespace(db=db, match=match, video=video, coach=coach_client, coach_user=coach, author=author_client,
                           author_user=author, crew=crew_client, crew_user=crew, other=other_client,
                           other_coach=other_coach_client, admin=admin_client, plain=plain_client)


def post_video_share(client, video, days="7"):
    return client.post(f"/share-links/videos/{video.id}", data={"days": days}, follow_redirects=False)


def make_code(world, user=None, days="7"):
    return share.create_video_link(world.db, user or world.coach_user, world.video, days)


@pytest.mark.parametrize("who,status", [("admin", 303), ("coach", 303), ("other_coach", 303), ("author", 303),
                                        ("crew", 303), ("other", 403), ("plain", 403)])
def test_permission_matrix_for_creating_a_recording_link(world, who, status):
    assert post_video_share(getattr(world, who), world.video).status_code == status
    assert (world.db.scalar(select(ShareLink)) is not None) is (status == 303)


def test_anonymous_cannot_create_and_unknown_recording_is_404(world, anon_client):
    assert post_video_share(anon_client, world.video).status_code == 401
    assert world.coach.post("/share-links/videos/9999", data={"days": "7"}).status_code == 404
    assert world.db.scalar(select(ShareLink)) is None


def test_permission_function_follows_roles_and_match_relation(world):
    users = {"admin": SimpleNamespace(id=900, is_active=True, roles={"admin"}),
             "ref_roles_only": SimpleNamespace(id=901, is_active=True, roles={"referee"}),
             "inactive": SimpleNamespace(id=world.coach_user.id, is_active=False, roles={"coach"})}
    assert permissions.can_share_video(users["admin"], world.video)
    assert not permissions.can_share_video(users["ref_roles_only"], world.video)
    assert not permissions.can_share_video(users["inactive"], world.video)
    assert not permissions.can_share_video(None, world.video)
    assert permissions.can_share_video(world.crew_user, world.video) and permissions.can_share_video(world.author_user, world.video)


def test_creation_flow_shows_the_code_once_in_a_cookie_not_in_the_url(world, anon_client):
    r = post_video_share(world.coach, world.video, "30")
    assert r.status_code == 303 and r.headers["location"] == "/share-links/created"
    assert "Path=/share-links" in r.headers["set-cookie"] and "HttpOnly" in r.headers["set-cookie"]
    page = world.coach.get("/share-links/created")
    assert "Link do nagrania jest gotowy" in page.text and "Wróć do meczu" in page.text
    code = re.search(r'value="http://testserver/s/([A-Za-z0-9_-]{43})"', page.text).group(1)
    assert anon_client.get(f"/s/{code}").status_code == 200
    again = world.coach.get("/share-links/created")
    assert code not in again.text and "tylko raz" in again.text
    link = world.db.scalar(select(ShareLink))
    assert link.token_hash != code and link.video_id == world.video.id and link.items == []


@pytest.mark.parametrize("days,retention,expected_days", [("30", 3, 3), ("1", 3, 1), ("7", None, 7)])
def test_validity_never_exceeds_the_recordings_retention(world, days, retention, expected_days):
    world.video.expires_at = utcnow() + timedelta(days=retention) if retention else None
    world.db.commit()
    link, _ = make_code(world, days=days)
    assert abs((link.expires_at - utcnow()) - timedelta(days=expected_days)) < timedelta(minutes=1)
    if retention and expected_days == retention:
        assert link.expires_at == world.video.expires_at


def test_bad_days_are_refused(world):
    for days in ("", "5", "abc"):
        r = post_video_share(world.coach, world.video, days)
        assert r.status_code == 422 and "Wybierz ważność linku" in r.json()["detail"]
    assert world.db.scalar(select(ShareLink)) is None


@pytest.mark.parametrize("case,fragment", [
    ("purged", "usunięte"), ("processing", "nie jest jeszcze gotowe"), ("error", "nie jest jeszcze gotowe"),
    ("no_file", "nie ma na serwerze"), ("overdue", "Okres przechowywania"), ("no_path", "nie jest jeszcze gotowe")])
def test_creation_is_refused_for_a_recording_that_is_not_playable(world, case, fragment):
    video = world.video
    if case == "purged":
        video.purged_at, video.proxy_path = utcnow(), None
    elif case in ("processing", "error"):
        video.status = case
    elif case == "no_file":
        storage.delete(video.proxy_path)
    elif case == "overdue":
        video.expires_at = utcnow() - timedelta(minutes=1)
    else:
        video.proxy_path = None
    world.db.commit()
    r = post_video_share(world.coach, video)
    assert r.status_code == 409 and fragment in r.json()["detail"]
    assert "set-cookie" not in r.headers and world.db.scalar(select(ShareLink)) is None


def test_public_page_shows_only_video_match_title_and_expiry(world, anon_client):
    clip = Clip(match_id=world.match.id, video_id=world.video.id, author_id=world.coach_user.id, time_sec=10,
                description="SEKRET-OPIS", status="new")
    world.db.add(clip)
    world.db.flush()
    world.db.add(Comment(match_id=world.match.id, author_id=world.coach_user.id, body="SEKRET-KOMENTARZ"))
    world.db.commit()
    link, code = make_code(world)
    page = anon_client.get(f"/s/{code}")
    assert page.status_code == 200 and "<video" in page.text and f"/s/{code}/video/file" in page.text
    assert "28.10.2026 · Legia – Wisła" in page.text and "II liga" in page.text and "cały mecz" in page.text
    assert link.expires_at.strftime("%Y") in page.text and "Link jest ważny do" in page.text
    assert "2026-10-28_Legia-Wisla_caly-mecz.mp4" in page.text
    assert not any(secret in page.text for secret in SECRETS), page.text
    assert "set-cookie" not in page.headers
    assert re.findall(r'href="([^"]+)"', page.text).count(f"/s/{code}/video/download") == 1
    assert "/matches/" not in page.text and "/clips/" not in page.text


def test_file_route_streams_ranges_and_download_is_an_attachment(world, anon_client):
    _, code = make_code(world)
    full = anon_client.get(f"/s/{code}/video/file")
    assert full.status_code == 200 and full.content == CONTENT and full.headers["content-type"] == "video/mp4"
    assert full.headers["accept-ranges"] == "bytes" and "content-disposition" not in full.headers
    part = anon_client.get(f"/s/{code}/video/file", headers={"Range": "bytes=100-199"})
    assert part.status_code == 206 and part.content == CONTENT[100:200]
    assert part.headers["content-range"] == f"bytes 100-199/{len(CONTENT)}"
    tail = anon_client.get(f"/s/{code}/video/file", headers={"Range": "bytes=-16"})
    assert tail.status_code == 206 and tail.content == CONTENT[-16:]
    download = anon_client.get(f"/s/{code}/video/download")
    assert download.status_code == 200 and download.content == CONTENT
    disposition = download.headers["content-disposition"]
    assert disposition.startswith("attachment") and ".mp4" in disposition
    assert "caly-mecz" in disposition and "SEKRET" not in disposition.upper()
    resumed = anon_client.get(f"/s/{code}/video/download", headers={"Range": "bytes=0-9"})
    assert resumed.status_code == 206 and resumed.content == CONTENT[:10]
    assert anon_client.head(f"/s/{code}/video/file").status_code == 200


def test_privacy_headers_on_every_recording_response(world, anon_client):
    _, code = make_code(world)
    for suffix, cache in (("", "no-store"), ("/video/file", "private, no-store"), ("/video/download", "no-store")):
        r = anon_client.get(f"/s/{code}{suffix}")
        assert r.status_code == 200, suffix
        assert r.headers["x-robots-tag"] == "noindex, nofollow" and r.headers["referrer-policy"] == "no-referrer"
        assert r.headers["cache-control"] == cache and "set-cookie" not in r.headers
    dead = anon_client.get("/s/" + "A" * 43 + "/video/file")
    assert dead.status_code == 404 and dead.headers["cache-control"] == "no-store"


def test_view_count_grows_only_on_page_get(world, anon_client):
    link, code = make_code(world)

    def views():
        world.db.refresh(link)
        return link.view_count

    anon_client.get(f"/s/{code}")
    anon_client.get(f"/s/{code}")
    assert views() == 2
    anon_client.head(f"/s/{code}")
    anon_client.get(f"/s/{code}/video/file")
    anon_client.get(f"/s/{code}/video/file", headers={"Range": "bytes=0-9"})
    anon_client.get(f"/s/{code}/video/download")
    anon_client.get("/s/" + "A" * 43)
    assert views() == 2


@pytest.mark.parametrize("state", ["expired", "revoked", "bad_format", "deleted_video"])
def test_dead_links_look_like_unknown_ones(world, anon_client, state):
    link, code = make_code(world)
    if state == "expired":
        link.expires_at = utcnow() - timedelta(seconds=1)
    elif state == "revoked":
        link.revoked_at = utcnow()
    elif state == "bad_format":
        code = "krótki"
    else:
        world.db.delete(world.video)
    world.db.commit()
    for suffix in ("", "/video/file", "/video/download"):
        got, base = anon_client.get(f"/s/{code}{suffix}"), anon_client.get(f"/s/{'A' * 43}{suffix}")
        assert got.status_code == 404 == base.status_code and got.text == base.text, (state, suffix)
        assert "set-cookie" not in got.headers and code not in got.text
    if state == "deleted_video":
        assert world.db.scalar(select(ShareLink)) is None  # ON DELETE CASCADE


def test_deleting_the_match_removes_its_recording_links(world):
    make_code(world)
    world.db.delete(world.match)
    world.db.commit()
    assert world.db.scalar(select(ShareLink)) is None


def test_clip_and_recording_codes_do_not_open_each_others_routes(world, anon_client):
    _, code = make_code(world)
    for suffix in ("/clips/1/file", "/clips/1/download", "/zip"):
        assert anon_client.get(f"/s/{code}{suffix}").status_code == 404
    clip = Clip(match_id=world.match.id, video_id=world.video.id, author_id=world.coach_user.id, time_sec=5,
                status="cut", clip_path="clips/x.mp4")
    world.db.add(clip)
    world.db.commit()
    with storage.open_write(clip.clip_path) as fh:
        fh.write(b"x" * 100)
    _, clip_code = share.create_link(world.db, world.coach_user, [str(clip.id)], "7")
    for suffix in ("/video/file", "/video/download"):
        assert anon_client.get(f"/s/{clip_code}{suffix}").status_code == 404
    assert anon_client.get(f"/s/{clip_code}").status_code == 200 and "<video" in anon_client.get(f"/s/{clip_code}").text


@pytest.mark.parametrize("how", ["purged", "not_ready", "file_removed", "due"])
def test_recording_gone_after_the_link_was_made_shows_a_clear_message(world, anon_client, how):
    link, code = make_code(world)
    video = world.video
    if how == "purged":
        video.purged_at, video.proxy_path = utcnow(), None
    elif how == "not_ready":
        video.status = "error"
    elif how == "file_removed":
        storage.delete(video.proxy_path)
    else:
        video.expires_at = utcnow() - timedelta(minutes=1)
    world.db.commit()
    for suffix in ("", "/video/file", "/video/download"):
        r = anon_client.get(f"/s/{code}{suffix}")
        assert r.status_code == 410 and "Nagranie jest niedostępne" in r.text and "<video" not in r.text, (how, suffix)
        assert r.headers["cache-control"] == "no-store" and r.headers["x-robots-tag"] == "noindex, nofollow"
        assert "Traceback" not in r.text and "set-cookie" not in r.headers
    world.db.refresh(link)
    assert link.view_count == 0


def test_revoke_rules_and_redirect_to_the_match_page(world, anon_client):
    mine, code = make_code(world, user=world.coach_user)
    by_author, author_code = make_code(world, user=world.author_user)
    assert world.other_coach.post(f"/share-links/{mine.id}/revoke").status_code == 403
    assert world.crew.post(f"/share-links/{mine.id}/revoke").status_code == 403
    assert world.author.post(f"/share-links/{mine.id}/revoke").status_code == 403
    assert anon_client.post(f"/share-links/{mine.id}/revoke").status_code == 401
    assert anon_client.get(f"/s/{code}").status_code == 200
    r = world.coach.post(f"/share-links/{mine.id}/revoke", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == f"/matches/{world.match.id}#nagrania"
    assert anon_client.get(f"/s/{code}").status_code == 404 and anon_client.get(f"/s/{code}/video/file").status_code == 404
    assert world.admin.post(f"/share-links/{by_author.id}/revoke", follow_redirects=False).status_code == 303
    assert anon_client.get(f"/s/{author_code}/video/download").status_code == 404
    assert world.coach.post(f"/share-links/{mine.id}/revoke", follow_redirects=False).status_code == 303  # idempotent


def test_match_page_offers_sharing_only_to_those_allowed_and_lists_active_links(world):
    mine, code = make_code(world, user=world.coach_user)
    other, _ = make_code(world, user=world.author_user)
    expired, _ = make_code(world, user=world.coach_user)
    expired.expires_at = utcnow() - timedelta(days=1)
    revoked, _ = make_code(world, user=world.coach_user)
    revoked.revoked_at = utcnow()
    world.db.commit()
    url = f"/matches/{world.match.id}"
    for who in ("coach", "other_coach", "admin", "author", "crew"):
        page = getattr(world, who).get(url).text
        assert "Udostępnij nagranie" in page and f'action="/share-links/videos/{world.video.id}"' in page, who
        assert 'name="days"' in page
        assert page.count('class="share-list"') == 1
    for who in ("other", "plain"):
        page = getattr(world, who).get(url).text
        assert "Udostępnij nagranie" not in page and "/share-links/videos/" not in page, who
    coach_page = world.coach.get(url).text
    assert f"/share-links/{mine.id}/revoke" in coach_page and f"/share-links/{other.id}/revoke" not in coach_page
    assert f"/share-links/{expired.id}/revoke" not in coach_page and f"/share-links/{revoked.id}/revoke" not in coach_page
    assert f"/share-links/{other.id}/revoke" in world.admin.get(url).text
    assert code not in coach_page
    assert "Udostępnij nagranie" in world.coach.get(f"/matches/{world.match.id}/videos-panel").text


@pytest.mark.parametrize("case", ["purged", "processing"])
def test_no_share_controls_for_a_recording_that_is_not_ready(world, case):
    if case == "purged":
        world.video.purged_at, world.video.proxy_path = utcnow(), None
    else:
        world.video.status = "processing"
    world.db.commit()
    page = world.coach.get(f"/matches/{world.match.id}").text
    assert "Udostępnij nagranie" not in page and "/share-links/videos/" not in page


def test_only_ready_recordings_in_a_multi_video_match_are_offered(world):
    second = make_ready_video(world.db, world.match)
    third = Video(match_id=world.match.id, label="Q3", status="processing")
    world.db.add(third)
    world.db.commit()
    page = world.coach.get(f"/matches/{world.match.id}").text
    assert page.count("Udostępnij nagranie") == 2
    assert f"/share-links/videos/{second.id}" in page and f"/share-links/videos/{third.id}" not in page


def test_recording_links_are_not_listed_among_clip_links(world):
    make_code(world)
    assert share.active_links(world.db, 1) == []
    assert share.open_link(world.db, "A" * 43) is None


def test_audit_labels_creation_and_logs_the_download_without_the_code(world, anon_client, db):
    assert ("POST", "/share-links/videos/{video_id}") in audit.LABELS
    assert ("GET", "/s/{code}/video/download") in audit.DOWNLOADS
    post_video_share(world.coach, world.video)
    link = db.scalar(select(ShareLink))
    code = re.search(r'/s/([A-Za-z0-9_-]{43})', world.coach.get("/share-links/created").text).group(1)
    assert anon_client.get(f"/s/{code}/video/file").status_code == 200  # streaming is not a download
    assert anon_client.get(f"/s/{code}/video/download").status_code == 200
    assert anon_client.get(f"/s/{'A' * 43}/video/download").status_code == 404
    rows = events(db)
    assert [(e.action, e.user_id, e.target) for e in rows] == [
        ("share.create_video", world.coach_user.id, f"video {world.video.id}"), ("download.shared_video", None, "")]
    assert code not in str([(e.label, e.target) for e in rows]) and link.id


def test_code_is_redacted_in_logs_for_every_recording_path():
    code = "aB3_-" * 8 + "xyz"
    for suffix in ("", "/video", "/video/file", "/video/download"):
        assert logfilter.redact(f"GET /s/{code}{suffix}?x=1 HTTP/1.1") == f"GET /s/[ukryty]{suffix}?x=1 HTTP/1.1"
    record = logging.LogRecord("uvicorn.access", 20, "", 0, '%s - "%s %s HTTP/1.1" %d',
                                             ("1.2.3.4", "GET", f"/s/{code}/video/file", 206), None)
    logfilter.RedactTokens().filter(record)
    assert code not in record.getMessage() and "/s/[ukryty]/video/file" in record.getMessage()


def test_public_recording_filename_ignores_the_free_text_label(world):
    from app import services
    assert services.recording_filename(world.video).startswith("2026-10-28_Legia-Wisla_SEKRET")
    assert services.recording_filename(world.video, public=True) == "2026-10-28_Legia-Wisla_caly-mecz.mp4"


def test_json_request_for_a_recording_link_carries_what_the_page_shows_and_counts_the_visit_once(world, anon_client):
    link, code = make_code(world)
    r = anon_client.get(f"/s/{code}", headers={"Accept": "application/json"})
    assert r.status_code == 200
    assert r.json() == {"recording": True, "title": world.match.title, "level": "II liga", "content": "cały mecz",
                        "filename": "2026-10-28_Legia-Wisla_caly-mecz.mp4",
                        "expires": local(link.expires_at), "fps": 25.0}
    assert r.headers["cache-control"] == "no-store" and "set-cookie" not in r.headers
    assert all(secret not in r.text for secret in SECRETS)
    world.db.refresh(link)
    assert link.view_count == 1  # the shell page does not count, the one JSON request does
    anon_client.head(f"/s/{code}", headers={"Accept": "application/json"})
    anon_client.get(f"/s/{code}/video/file")
    world.db.refresh(link)
    assert link.view_count == 1
    anon_client.get(f"/s/{code}", headers={"Accept": "text/html"})  # the classic page counts its own visit
    world.db.refresh(link)
    assert link.view_count == 2


@pytest.mark.parametrize("how", ["purged", "not_ready", "file_removed", "due"])
def test_json_request_for_a_recording_that_is_gone_is_410_without_counting(world, anon_client, how):
    link, code = make_code(world)
    video = world.video
    if how == "purged":
        video.purged_at, video.proxy_path = utcnow(), None
    elif how == "not_ready":
        video.status = "error"
    elif how == "file_removed":
        storage.delete(video.proxy_path)
    else:
        video.expires_at = utcnow() - timedelta(minutes=1)
    world.db.commit()
    r = anon_client.get(f"/s/{code}", headers={"Accept": "application/json"})
    assert r.status_code == 410 and share.VIDEO_PROBLEMS[share.video_problem(video)] in r.json()["detail"]
    assert r.headers["cache-control"] == "no-store" and "set-cookie" not in r.headers
    world.db.refresh(link)
    assert link.view_count == 0


@pytest.mark.parametrize("state", ["expired", "revoked"])
def test_json_request_for_a_dead_recording_link_is_the_same_404_as_for_an_unknown_one(world, anon_client, state):
    link, code = make_code(world)
    setattr(link, "expires_at" if state == "expired" else "revoked_at", utcnow() - timedelta(seconds=1))
    world.db.commit()
    json = {"Accept": "application/json"}
    got, unknown = anon_client.get(f"/s/{code}", headers=json), anon_client.get(f"/s/{'A' * 43}", headers=json)
    assert got.status_code == 404 == unknown.status_code and got.text == unknown.text
    assert "detail" in got.json() and "set-cookie" not in got.headers


def test_revoking_a_recording_link_over_json_answers_204(world):
    link, _ = make_code(world)
    r = world.coach.post(f"/share-links/{link.id}/revoke", headers={"Accept": "application/json"},
                         follow_redirects=False)
    assert r.status_code == 204
    world.db.refresh(link)
    assert link.revoked_at is not None


# ---------- JSON for the Vue app ----------

JSON = {"Accept": "application/json"}


@pytest.mark.parametrize("who,status", [("admin", 201), ("coach", 201), ("other_coach", 201), ("author", 201),
                                        ("crew", 201), ("other", 403), ("plain", 403)])
def test_json_creation_returns_the_url_once_with_the_permission_matrix(world, who, status):
    r = getattr(world, who).post(f"/share-links/videos/{world.video.id}", data={"days": "7"}, headers=JSON)
    assert r.status_code == status
    if status == 201:
        code = r.json()["url"].rsplit("/", 1)[1]
        assert r.json()["url"] == f"http://testserver/s/{code}" and len(code) == 43
        assert r.headers["cache-control"] == "no-store" and r.headers["referrer-policy"] == "no-referrer"
        assert "set-cookie" not in r.headers  # no cookie round trip: the page shows the url straight away
        link = world.db.scalar(select(ShareLink))
        assert link.video_id == world.video.id and link.expires_at > utcnow() + timedelta(days=6)
    else:
        assert world.db.scalar(select(ShareLink)) is None


def test_json_creation_errors_are_json_and_need_session_and_csrf(world, anon_client):
    assert anon_client.post(f"/share-links/videos/{world.video.id}", data={"days": "7"}, headers=JSON).status_code == 401
    bad = world.coach.post(f"/share-links/videos/{world.video.id}", data={"days": "999"}, headers=JSON)
    assert bad.status_code == 422 and "Wybierz ważność linku" in bad.json()["detail"]
    world.video.status = "processing"
    world.db.commit()
    busy = world.coach.post(f"/share-links/videos/{world.video.id}", data={"days": "7"}, headers=JSON)
    assert busy.status_code == 409 and "Nie można udostępnić nagrania" in busy.json()["detail"]
    token = world.coach.headers.pop("X-CSRF-Token")
    assert world.coach.post(f"/share-links/videos/{world.video.id}", data={"days": "7"}, headers=JSON).status_code == 403
    world.coach.headers["X-CSRF-Token"] = token
    assert world.db.scalar(select(ShareLink)) is None


def test_match_json_offers_sharing_only_to_those_allowed_and_lists_active_links(world):
    mine, code = make_code(world, user=world.coach_user)
    other, _ = make_code(world, user=world.author_user)
    expired, _ = make_code(world, user=world.coach_user)
    expired.expires_at = utcnow() - timedelta(days=1)
    revoked, _ = make_code(world, user=world.coach_user)
    revoked.revoked_at = utcnow()
    world.db.commit()
    url = f"/api/frontend/matches/{world.match.id}"
    for who in ("coach", "other_coach", "admin", "author", "crew"):
        sharing = getattr(world, who).get(url).json()["videos"][0]["sharing"]
        assert sharing["days"] == list(config.SHARE_DAYS) and sharing["default_days"] == config.SHARE_DEFAULT_DAYS, who
        assert sharing["expires"] == (local(world.video.expires_at) if world.video.expires_at else None)
        assert {link["id"] for link in sharing["links"]} == {mine.id, other.id}, who
    for who in ("other", "plain"):
        assert getattr(world, who).get(url).json()["videos"][0]["sharing"] is None, who
    by_id = {link["id"]: link for link in world.coach.get(url).json()["videos"][0]["sharing"]["links"]}
    assert by_id[mine.id]["can_revoke"] is True and by_id[other.id]["can_revoke"] is False
    assert by_id[other.id]["creator"] == world.author_user.name and by_id[mine.id]["views"] == 0
    assert world.admin.get(url).json()["videos"][0]["sharing"]["links"][0]["can_revoke"] is True
    assert code not in world.coach.get(url).text  # the code exists only in the answer to the creation


@pytest.mark.parametrize("case", ["purged", "processing"])
def test_match_json_has_no_sharing_for_a_recording_that_is_not_ready(world, case):
    if case == "purged":
        world.video.purged_at, world.video.proxy_path = utcnow(), None
    else:
        world.video.status = "processing"
    world.db.commit()
    assert world.coach.get(f"/api/frontend/matches/{world.match.id}").json()["videos"][0]["sharing"] is None


def test_revoke_json_follows_the_rules_for_recording_links(world, anon_client):
    mine, code = make_code(world, user=world.coach_user)
    assert world.other_coach.post(f"/share-links/{mine.id}/revoke", headers=JSON).status_code == 403
    assert anon_client.post(f"/share-links/{mine.id}/revoke", headers=JSON).status_code == 401
    assert anon_client.get(f"/s/{code}", headers=JSON).status_code == 200
    assert world.coach.post(f"/share-links/{mine.id}/revoke", headers=JSON).status_code == 204
    assert anon_client.get(f"/s/{code}", headers=JSON).status_code == 404
    assert world.coach.get(f"/api/frontend/matches/{world.match.id}").json()["videos"][0]["sharing"]["links"] == []


def test_creating_from_json_is_audited_without_the_code(world, db):
    r = world.coach.post(f"/share-links/videos/{world.video.id}", data={"days": "7"}, headers=JSON)
    code = r.json()["url"].rsplit("/", 1)[1]
    rows = events(db)
    assert [(e.action, e.target) for e in rows] == [("share.create_video", f"video {world.video.id}")]
    assert code not in str([(e.label, e.target) for e in rows])
