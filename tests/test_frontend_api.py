from app.models import Clip, Comment, Rating
from app.storage import storage
from tests.helpers import PASSWORD, make_match, make_ready_video, make_standalone_clip, make_user, mark_periods


BASE = "/api/frontend"


def test_anonymous_session_and_matches_require_login(anon_client):
    for path in ("/session", "/matches", "/matches/1", "/clips/1"):
        response = anon_client.get(BASE + path)
        assert response.status_code == 401
        assert response.headers["content-type"].startswith("application/json")


def test_login_csrf_session_and_logout(anon_client, db):
    user = make_user(db)
    credentials = {"email": user.email, "password": PASSWORD}
    assert anon_client.post(BASE + "/login", data=credentials).status_code == 403
    bootstrap = anon_client.get(BASE + "/csrf")
    assert bootstrap.headers["Cache-Control"] == "no-store"
    headers = {"X-CSRF-Token": bootstrap.json()["csrf_token"]}
    invalid = anon_client.post(BASE + "/login", data={**credentials, "password": "wrong"}, headers=headers)
    assert invalid.status_code == 401
    response = anon_client.post(BASE + "/login", data=credentials, headers=headers)
    assert response.status_code == 200
    assert response.json()["user"]["id"] == user.id
    assert "password_hash" not in response.text
    session = anon_client.get(BASE + "/session")
    assert session.json()["csrf_token"] == response.json()["csrf_token"]
    assert session.headers["Cache-Control"] == "no-store"
    assert anon_client.post(BASE + "/logout").status_code == 403
    assert anon_client.post(BASE + "/logout", headers=headers).status_code == 403
    assert anon_client.post(BASE + "/logout", headers={"X-CSRF-Token": session.json()["csrf_token"]}).status_code == 204
    assert anon_client.get(BASE + "/session").status_code == 401


def test_matches_filters_and_pagination(make_client, db):
    client, user = make_client("referee")
    own = make_match(db, created_by=user)
    make_match(db)
    response = client.get(BASE + "/matches?mine=1")
    assert response.status_code == 200
    data = response.json()
    assert data["total"] == 1
    assert data["items"][0]["id"] == own.id
    assert data["items"][0]["teams"] == "Legia – Wisła"
    assert data["items"][0]["officials"][0]["name"]
    assert data["items"][0]["state"]["label"]
    assert data["items"][0]["has_scoresheet"] is False
    assert response.headers["Cache-Control"] == "no-store"
    assert client.get(BASE + "/matches?date_from=2027-01-01").json()["total"] == 0
    assert client.get(BASE + "/matches?level=Nieistniejąca").json()["total"] == 0
    assert client.get(BASE + "/matches?date_from=bad").json()["errors"]
    assert client.get(BASE + "/matches?page=999").json()["page"] == 1


def test_match_detail_scopes_clips_and_preserves_recording_permissions(db, make_client):
    client, _ = make_client("referee")
    match = make_match(db)
    other = make_match(db)
    video = make_ready_video(db, match)
    other_video = make_ready_video(db, other)
    clip = Clip(match_id=match.id, video_id=video.id, time_sec=74, description="Kontakt")
    db.add_all([clip, Clip(match_id=other.id, video_id=other_video.id, time_sec=80)])
    db.commit()

    response = client.get(f"{BASE}/matches/{match.id}?page=99")
    assert response.status_code == 200
    data = response.json()
    assert data["id"] == match.id
    assert data["videos"][0]["can_play"] is True
    assert data["can_edit"] is False
    assert data["can_upload"] is False
    assert data["clips"]["page"] == 1
    assert [item["id"] for item in data["clips"]["items"]] == [clip.id]
    assert "proxy_path" not in data["videos"][0]

    video.purged_at = match.created_at
    db.commit()
    assert client.get(f"{BASE}/matches/{match.id}").json()["videos"][0]["can_play"] is False
    assert client.get(f"{BASE}/matches/99999").status_code == 404


def test_clip_detail_exposes_feedback_and_only_available_media(db, make_client):
    client, user = make_client("coach")
    match = make_match(db)
    recording = make_ready_video(db, match)
    clip = Clip(match_id=match.id, video_id=recording.id, time_sec=74, status="queued")
    db.add(clip)
    db.flush()
    db.add_all([
        Rating(clip_id=clip.id, coach_id=user.id, verdict="correct", comment="Dobra decyzja."),
        Comment(clip_id=clip.id, author_id=user.id, body="Sprawdź ustawienie.\nDruga linia."),
    ])
    db.commit()
    url = f"{BASE}/clips/{clip.id}"
    response = client.get(url)
    assert response.headers["Cache-Control"] == "no-store"
    data = response.json()
    assert data["stream_url"] is None
    assert data["status_key"] == "queued"
    assert data["unavailable"] is False
    assert data["recording"] == {"video_id": recording.id, "t": 74.0}
    assert data["ratings"][0]["verdict"] == "prawidłowa"
    assert data["comments"][0]["text"] == "Sprawdź ustawienie.\nDruga linia."

    clip.status = "cut"
    clip.clip_path = f"clips/{clip.id}.mp4"
    clip.clip_version = 2
    db.commit()
    assert client.get(url).json()["unavailable"] is True
    with storage.open_write(clip.clip_path) as file:
        file.write(b"test clip")
    assert client.get(url).json()["stream_url"] == f"/clips/{clip.id}/file?v=2"
    assert client.get(f"{BASE}/clips/99999").status_code == 404


def test_vue_writes_use_existing_match_and_feedback_rules(db, make_client):
    coach, user = make_client("coach")
    referee, _ = make_client("referee")
    json = {"Accept": "application/json"}
    new_form = coach.get("/matches/new", headers=json).json()
    assert new_form["can_manage_leagues"] is True
    form = new_form["values"]
    response = coach.post("/matches", data=form, headers=json)
    assert response.status_code == 422
    assert isinstance(response.json()["detail"], str)
    form.update(cc_name="Anna Nowak", u1_name="Ewa Nowak", team_a_name="Legia")
    response = coach.post("/matches", data=form, headers=json)
    assert response.status_code == 201
    match_id = response.json()["id"]
    assert coach.get(f"/matches/{match_id}/edit", headers=json).json()["values"]["team_a_name"] == "Legia"
    assert referee.get(f"/matches/{match_id}/edit", headers=json).status_code == 403
    match = make_match(db, created_by=user)
    video = make_ready_video(db, match)
    clip = Clip(match_id=match.id, video_id=video.id, time_sec=60)
    db.add(clip)
    db.commit()
    assert referee.post(f"/clips/{clip.id}/rating", data={"verdict": "correct"}, headers=json).status_code == 403
    assert coach.post(f"/clips/{clip.id}/rating", data={"verdict": "correct"}, headers=json).status_code == 204
    assert coach.post(f"/clips/{clip.id}/comments", data={"body": "Sprawdź decyzję."}, headers=json).status_code == 204
    library = coach.get(f"{BASE}/clips?match_id={match.id}&rating=correct").json()
    assert [item["id"] for item in library["items"]] == [clip.id]
    assert library["items"][0]["comments"] == 1


def test_vue_notes_preview_and_commit(db, make_client):
    coach, user = make_client("coach")
    match = make_match(db, created_by=user)
    video = make_ready_video(db, match)
    preview = coach.post(f"/api/videos/{video.id}/notes/preview", json={"text": "1:14 kontakt\n99:00 poza"})
    assert preview.status_code == 200
    assert [row["in_range"] for row in preview.json()["rows"]] == [True, False]
    saved = coach.post(
        f"/videos/{video.id}/notes/commit",
        data={"count": "2", "include_0": "1", "time_0": "1:14", "desc_0": "Kontakt"},
        headers={"Accept": "application/json"},
    )
    assert saved.json() == {"created": 1, "skipped": 0}
    assert coach.get(f"/api/videos/{video.id}/state").json()["clips"][0]["description"] == "Kontakt"


def test_vue_training_and_assessment_workflows_keep_access_controls(db, make_client):
    coach, user = make_client("coach")
    outsider, _ = make_client("referee")
    json_headers = {"Accept": "application/json"}
    group = coach.post("/groups", data={"name": "Sędziowie"}, headers=json_headers).json()["id"]
    assert outsider.get(f"/groups/{group}", headers=json_headers).status_code == 404
    assert coach.get(f"/groups/{group}/review", headers=json_headers).json()["items"] == []
    training_set = coach.post("/sets", data={"name": "Szkolenie"}, headers=json_headers).json()["id"]
    assert coach.post(f"/sets/{training_set}/groups", data={"group_id": str(group)}, headers=json_headers).is_success
    assert coach.get(f"/groups/{group}", headers=json_headers).json()["pinned"][0]["id"] == training_set
    assert outsider.get(f"/sets/{training_set}", headers=json_headers).json()["can_edit"] is False

    match = make_match(db, created_by=user)
    response = coach.post(f"/matches/{match.id}/sheets", headers=json_headers)
    assert response.is_success
    sheet_id = response.json()["id"]
    sheet = coach.get(f"/sheets/{sheet_id}/edit", headers=json_headers).json()
    assert sheet["columns"] and sheet["can_edit"]
    assert outsider.get(f"/sheets/{sheet_id}", headers=json_headers).status_code == 404
    own = outsider.post("/self-assessments/new", headers=json_headers).json()["id"]
    assessment = outsider.get(f"/self-assessments/{own}/edit", headers=json_headers).json()
    assert assessment["match_id"] is None and assessment["questions"]
    assert coach.get(f"/self-assessments/{own}", headers=json_headers).status_code == 404


def test_vue_admin_data_excludes_credentials_and_uses_role_gates(admin, make_client):
    administrator, _ = admin
    referee, _ = make_client("referee")
    headers = {"Accept": "application/json"}
    assert referee.get("/admin/users", headers=headers).status_code == 403
    response = administrator.get("/admin/users", headers=headers)
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    assert all("password_hash" not in row for row in response.json()["items"])
    assert administrator.get("/admin/categories", headers=headers).json()["items"]
    assert "usage" in administrator.get("/admin/retention", headers=headers).json()


def test_csrf_bootstrap_reuses_the_cookie_so_other_tabs_keep_working(anon_client, db):
    first = anon_client.get(BASE + "/csrf")
    assert first.cookies.get("rc_csrf") == first.json()["csrf_token"]
    cookie_token = anon_client.cookies.get("rc_csrf")
    second = anon_client.get(BASE + "/csrf")
    assert second.json() == first.json()
    assert "set-cookie" not in second.headers
    assert anon_client.cookies.get("rc_csrf") == cookie_token
    user = make_user(db)
    login = anon_client.post(BASE + "/login", data={"email": user.email, "password": PASSWORD},
                             headers={"Accept": "application/json", "X-CSRF-Token": first.json()["csrf_token"]})
    assert login.status_code == 200


def test_routes_that_serve_html_and_json_vary_on_accept(anon_client, client):
    for response in (anon_client.get("/set-password/abc"), anon_client.get(BASE + "/session"), client.get("/health"),
                     client.get("/matches/new", headers={"Accept": "application/json"})):
        assert "accept" in response.headers.get("vary", "").lower()
    assert "vary" not in anon_client.get("/static/app.css").headers


def test_clips_without_a_match_are_flagged_and_have_their_own_editor_and_no_match_links(db, make_client):
    client, user = make_client("referee")
    clip = make_standalone_clip(db, user, description="Trening")
    match = make_match(db, created_by=user)
    regular = Clip(match_id=match.id, video_id=make_ready_video(db, match).id, time_sec=5)
    db.add(regular)
    db.commit()
    detail = client.get(f"{BASE}/clips/{clip.id}").json()
    assert detail["standalone"] is True and detail["adjust"] is None and detail["league"] == "II liga"
    assert detail["editor"]["standalone"] is True and detail["editor"]["header"]["levels"] == [{"value": "II liga", "label": "II liga"}]
    assert detail["previous"] is None and detail["next"] is None and detail["recording"] is None
    library = {item["id"]: item for item in client.get(f"{BASE}/clips").json()["items"]}
    assert library[clip.id]["standalone"] is True
    assert client.get(f"{BASE}/clips/{regular.id}").json()["standalone"] is False


def test_carrier_matches_and_their_videos_are_not_pages(db, make_client):
    client, user = make_client("admin")
    clip = make_standalone_clip(db, user)
    assert client.get(f"{BASE}/matches/{clip.match_id}").status_code == 404
    assert client.get(f"{BASE}/matches").json()["total"] == 0
    assert client.get(f"/api/videos/{clip.video_id}/state").status_code == 404


def test_session_and_admin_tell_the_vue_app_what_the_user_may_open(make_client):
    admin, _ = make_client("admin")
    referee, _ = make_client("referee")
    coach, _ = make_client("coach")
    json = {"Accept": "application/json"}
    assert admin.get(BASE + "/session").json()["user"]["can_add_standalone_clip"] is True
    assert referee.get(BASE + "/session").json()["user"]["can_add_standalone_clip"] is True
    assert referee.get("/admin", headers=json).status_code == 403
    sections = [item["id"] for item in admin.get("/admin", headers=json).json()["sections"]]
    assert sections == ["users", "categories", "sheet-elements", "leagues", "tags", "retention", "activity", "audit"]
    assert [item["id"] for item in coach.get("/admin", headers=json).json()["sections"]] == [
        "categories", "sheet-elements", "leagues", "tags"]


def test_admin_rejection_actions_answer_json_for_the_vue_app(db, client):
    from app.models import UploadRejection
    from app.timeutil import utcnow
    json = {"Accept": "application/json"}
    rows = [UploadRejection(created_at=utcnow(), filename=f"plik{i}.mp4", size_bytes=10, free_bytes=1) for i in range(2)]
    db.add_all(rows)
    db.commit()
    one = client.post(f"/admin/retention/rejections/{rows[0].id}/delete", headers=json, follow_redirects=False)
    assert one.status_code == 200 and one.json()["target"] == "/admin/retention"
    both = client.post("/admin/retention/rejections/clear", headers=json, follow_redirects=False)
    assert both.status_code == 200 and "1" in both.json()["notice"]
    assert client.get("/admin/retention", headers=json).json()["rejections"] == []


def test_admin_json_does_not_present_a_clip_without_a_match_as_a_match(db, make_client):
    from sqlalchemy import select
    from app.models import League
    from app.timeutil import utcnow
    admin, _ = make_client("admin")
    referee, referee_user = make_client("referee")
    json = {"Accept": "application/json"}
    clip = make_standalone_clip(db, referee_user, cut=False)
    clip.video.expires_at = utcnow()
    db.commit()
    retention = admin.get("/admin/retention", headers=json).json()
    row = next(item for item in retention["items"] if item["id"] == clip.video_id)
    assert row["match_id"] is None and row["match"] == "Klip bez meczu · II liga"
    leagues = {item["name"]: item for item in admin.get("/admin/leagues", headers=json).json()["items"]}
    assert leagues["II liga"]["clips"] == 1 and leagues["II liga"]["used"] == 0
    league = db.scalar(select(League).where(League.name == "II liga"))
    refused = admin.post(f"/admin/leagues/{league.id}/delete", headers=json)
    assert refused.status_code == 409 and "klipach bez meczu (1)" in refused.json()["detail"]


def test_notification_context_for_a_clip_without_a_match(db, make_client):
    from sqlalchemy import select
    from app import groups
    from app.models import GroupMember, Notification
    coach, coach_user = make_client("coach")
    referee, referee_user = make_client("referee")
    group = groups.create_group(db, coach_user, "Grupa", "")
    group.members.append(GroupMember(user_id=referee_user.id, role="referee"))
    db.commit()
    clip = make_standalone_clip(db, referee_user)
    clip.described_at = clip.created_at
    db.commit()
    assert coach.post(f"/clips/{clip.id}/rating", data={"verdict": "incorrect", "comment": "x"},
                      headers={"Accept": "application/json"}).status_code in (200, 201, 204)
    assert db.scalar(select(Notification).where(Notification.recipient_id == referee_user.id)).clip_id == clip.id
    items = referee.get("/notifications", headers={"Accept": "application/json"}).json()["items"]
    assert items[0]["context"] == "klip bez meczu"
    assert items[0]["moment"] == ""


def test_match_detail_reports_recording_progress_expiry_missing_quarters_and_download(db, make_client):
    from datetime import timedelta
    from app.models import Job
    from app.timeutil import utcnow

    coach, _ = make_client("coach")
    match = make_match(db)
    ready = make_ready_video(db, match)
    ready.expires_at = utcnow() + timedelta(days=3)
    ready.proxy_bytes = 5_000
    converting = make_ready_video(db, match)
    converting.status, converting.proxy_path = "processing", None
    db.add(Job(type="transcode", status="running", progress=0.42, video_id=converting.id))
    waiting = make_ready_video(db, match)
    waiting.status, waiting.proxy_path = "queued", None
    db.commit()

    videos = {video["id"]: video for video in coach.get(f"{BASE}/matches/{match.id}").json()["videos"]}
    assert videos[ready.id]["missing_periods"] == ["Q1", "Q2", "Q3", "Q4"]
    assert videos[ready.id]["expires_on"] and videos[ready.id]["expiry_note"].startswith("pełne nagranie")
    assert videos[ready.id]["can_download"] is True and videos[ready.id]["download_bytes"] == 5_000
    assert videos[ready.id]["progress"] is None and videos[ready.id]["queue_note"] is None
    assert videos[converting.id]["progress"] == 42 and videos[converting.id]["queue_note"] is None
    assert videos[converting.id]["can_download"] is False and videos[converting.id]["missing_periods"] == []
    assert videos[waiting.id]["progress"] is None and videos[waiting.id]["queue_note"]

    mark_periods(db, ready)
    assert coach.get(f"{BASE}/matches/{match.id}").json()["videos"][0]["missing_periods"] == []

    outsider, _ = make_client("referee", email="outsider@example.com")
    assert outsider.get(f"{BASE}/matches/{match.id}").json()["videos"][0]["can_download"] is False


def test_match_detail_counts_undescribed_clips_and_filters_the_list(db, make_client):
    from datetime import datetime

    coach, user = make_client("coach")
    match = make_match(db, officials=(("CC", user), ("U1", "Kasia Żółć")), created_by=user)
    video = mark_periods(db, make_ready_video(db, match))
    described = Clip(match_id=match.id, video_id=video.id, time_sec=10, described_at=datetime(2026, 10, 29))
    open_clip = Clip(match_id=match.id, video_id=video.id, time_sec=200)
    db.add_all([described, open_clip])
    db.commit()

    data = coach.get(f"{BASE}/matches/{match.id}").json()
    assert data["me"] == user.id and data["created_by"] == user.name
    assert [team["hex"] for team in data["teams_detail"]][0]
    assert (data["clips"]["all_total"], data["clips"]["undescribed"]) == (2, 1)
    assert data["clips"]["share_limit"] > 0 and data["clips"]["options"]["person"]

    filtered = coach.get(f"{BASE}/matches/{match.id}?described=0&period=Q2").json()["clips"]
    assert [item["id"] for item in filtered["items"]] == [open_clip.id]
    assert filtered["filters"]["described"] == "0" and filtered["filters"]["period"] == "Q2"
    assert (filtered["total"], filtered["all_total"]) == (1, 2)
