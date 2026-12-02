import fcntl
from datetime import datetime, timedelta

import pytest

from app import activity, config, health, uploads
from app.db import SessionLocal
from app.models import AuditEvent, Clip, Job, UploadSession
from app.routers import uploads as uploads_router
from app.storage import storage
from app.timeutil import to_local, utcnow
from tests.helpers import make_match, make_ready_video, make_upload, tus_create, tus_patch

NOW = datetime(2026, 11, 20, 12, 0, 0)


def add_job(db, video, type_="transcode", status="pending", progress=0.0, error=None, minutes_ago=5, **kw):
    when = utcnow() - timedelta(minutes=minutes_ago)
    job = Job(type=type_, status=status, progress=progress, error=error, video_id=video.id, created_at=when,
              started_at=when if status != "pending" else None,
              finished_at=when if status in ("done", "error") else None, **kw)
    db.add(job)
    db.commit()
    return job


# --- access -------------------------------------------------------------------------------------

def test_tab_is_for_administrators_only(make_client, anon_client, db):
    admin_client, _ = make_client("admin")
    page = admin_client.get("/admin/activity")
    assert page.status_code == 200 and "Trwające" in page.text and 'href="/admin/activity"' in page.text
    for role in ("coach", "referee"):
        other, _ = make_client(role)
        assert other.get("/admin/activity").status_code == 403
        assert other.get("/admin/activity/panel").status_code == 403
    coach, _ = make_client("coach")
    assert 'href="/admin/activity"' not in coach.get("/admin/categories").text
    assert anon_client.get("/admin/activity", follow_redirects=False).status_code in (303, 401)
    assert anon_client.get("/admin/activity/panel", follow_redirects=False).status_code in (303, 401)


def test_empty_states_and_summary(client, db, disk_room):
    page = client.get("/admin/activity").text
    assert "Nic się teraz nie wgrywa." in page and "Kolejka konwersji jest pusta." in page
    assert "Brak błędów konwersji." in page
    assert 'id="activity-summary"' in page and "Największy plik" in page


def test_panel_is_a_polling_fragment(client, db):
    fragment = client.get("/admin/activity/panel")
    assert "<html" not in fragment.text and 'id="activity"' in fragment.text
    assert 'hx-get="/admin/activity/panel"' in fragment.text and "[!document.hidden]" in fragment.text
    assert fragment.headers["cache-control"] == "no-store"
    assert 'hx-get="/admin/activity/panel"' in client.get("/admin/activity").text


# --- uploads ------------------------------------------------------------------------------------

def test_lists_uploads_with_progress_speed_and_state(client, admin, db, disk_room):
    match = make_match(db)
    user = admin[1]
    active = make_upload(db, user, match, size=10_000, offset=2500, silent_minutes=2, running_minutes=10,
                        filename="aktywny.mp4")
    other = make_upload(db, user, match, size=8000, offset=800, silent_minutes=61, running_minutes=30,
                       filename="bezczynny.mp4")
    done = make_upload(db, user, match, size=100, offset=100, filename="gotowy.mp4")
    page = client.get("/admin/activity").text
    assert "aktywny.mp4" in page and "bezczynny.mp4" in page and "gotowy.mp4" not in page
    rows = {r.filename: r for r in activity.running_uploads(db, utcnow())}
    assert rows["aktywny.mp4"].percent == 25 and not rows["aktywny.mp4"].idle
    assert rows["aktywny.mp4"].reserved == 10_000 + 1000 - 2500
    assert rows["aktywny.mp4"].speed == pytest.approx(2500 / (10 * 60))
    assert rows["bezczynny.mp4"].idle and rows["bezczynny.mp4"].reserved == 0
    assert "25%" in page and "10%" in page and "2 min temu" in page and "bezczynny" in page and "aktywny" in page
    assert f'/matches/{match.id}' in page and admin[1].name in page and "Anuluj" in page
    expires = uploads.expires_at(other)
    assert to_local(expires).strftime("%d.%m.") in page
    for secret in (active.id, other.id, done.id):
        assert secret not in page


def test_speed_is_empty_for_a_fresh_upload(client, admin, db, disk_room):
    match = make_match(db)
    make_upload(db, admin[1], match, offset=0)
    make_upload(db, admin[1], match, offset=500, running_minutes=0.01, filename="chwila.mp4")
    assert [r.speed for r in activity.running_uploads(db, utcnow())] == [None, None]


# --- admin cancel -------------------------------------------------------------------------------

def cancel(client, db, up, **kw):
    return client.post("/admin/activity/uploads/cancel", data={"upload_id": activity.handle(up.id)},
                       follow_redirects=False, **kw)


def test_admin_cancel_frees_reservation_removes_part_and_is_audited(client, admin, make_client, db, disk_room):
    owner_client, owner = make_client("coach", name="Ewa Trener")
    match = make_match(db)
    up = make_upload(db, owner, match, size=10_000, offset=2000, filename="duzy.mp4")
    up_id = up.id
    path = storage.local_path(uploads.part_key(up.id))
    path.write_bytes(b"x" * 10)
    before = uploads.reserved_bytes(db)
    assert before == 9000
    response = cancel(client, db, up)
    assert response.status_code == 303 and response.headers["location"] == "/admin/activity"
    db.expire_all()
    assert db.get(UploadSession, up_id) is None and not path.exists()
    assert uploads.reserved_bytes(db) == 0
    page = client.get("/admin/activity").text
    assert "Przerwano wgrywanie pliku „duzy.mp4” (Ewa Trener)" in page and "Nic się teraz nie wgrywa." in page
    event = db.query(AuditEvent).filter_by(action="upload.admin_cancel").one()
    assert event.user_id == admin[1].id and event.status_code == 303
    assert event.label == "Przerwanie wgrywania nagrania przez administratora"
    assert event.target == f"match {match.id}, user {owner.id}"
    assert up_id not in " ".join(str(v) for v in (event.target, event.label))


def test_cancelled_upload_ends_for_its_owner_with_404_and_can_restart(make_client, client, db, disk_room):
    owner, user = make_client("coach")
    match = make_match(db)
    url = tus_create(owner, match.id, 4000).headers["Location"]
    assert tus_patch(owner, url, 0, b"x" * 1000).status_code == 204
    up = db.get(UploadSession, url.rsplit("/", 1)[1])
    assert cancel(client, db, up).status_code == 303
    assert tus_patch(owner, url, 1000, b"x" * 10).status_code == 404
    assert tus_create(owner, match.id, 4000).status_code == 201


def test_cancel_needs_csrf_and_an_administrator(client, make_client, db, disk_room):
    match = make_match(db)
    coach, coach_user = make_client("coach")
    up = make_upload(db, coach_user, match)
    no_token = client.post("/admin/activity/uploads/cancel", data={"upload_id": activity.handle(up.id)},
                           headers={"X-CSRF-Token": ""})
    assert no_token.status_code == 403
    assert coach.post("/admin/activity/uploads/cancel", data={"upload_id": activity.handle(up.id)}).status_code == 403
    # the raw tus id is not accepted, only the page's handle
    raw = client.post("/admin/activity/uploads/cancel", data={"upload_id": up.id}, follow_redirects=False)
    assert raw.status_code == 303
    db.expire_all()
    assert db.get(UploadSession, up.id) is not None


def test_cancelling_a_vanished_upload_is_not_an_error(client, admin, db, disk_room):
    match = make_match(db)
    up = make_upload(db, admin[1], match)
    assert cancel(client, db, up).status_code == 303
    again = cancel(client, db, up)
    assert again.status_code == 303
    assert "już się zakończyło albo zostało przerwane" in client.get("/admin/activity").text


def test_cancel_works_while_a_patch_holds_the_file_lock(client, admin, db, disk_room):
    match = make_match(db)
    up = make_upload(db, admin[1], match, offset=100)
    up_id = up.id
    holder = storage.open_update(uploads.part_key(up.id))
    fcntl.flock(holder, fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        assert cancel(client, db, up).status_code == 303
    finally:
        holder.close()
    db.expire_all()
    assert db.get(UploadSession, up_id) is None
    assert not storage.local_path(uploads.part_key(up_id)).exists()


def test_patch_running_during_admin_cancel_ends_with_404(make_client, db, disk_room, monkeypatch):
    owner, user = make_client("coach")
    match = make_match(db)
    url = tus_create(owner, match.id, 8000).headers["Location"]
    upload_id = url.rsplit("/", 1)[1]
    real_append = uploads_router._append
    calls = []

    def cancelled_midway(session, up, fh, data):
        if not calls:
            calls.append(1)
            with uploads_router.SessionLocal() as other:  # what the admin handler does in its own request
                uploads.discard(other, other.get(UploadSession, upload_id))
        return real_append(session, up, fh, data)

    monkeypatch.setattr(uploads_router, "FLUSH_BYTES", 100)
    monkeypatch.setattr(uploads_router, "SessionLocal", SessionLocal, raising=False)
    monkeypatch.setattr(uploads_router, "_append", cancelled_midway)
    response = tus_patch(owner, url, 0, b"x" * 500)
    assert response.status_code == 404 and "przerwane" in response.json()["detail"]
    db.expire_all()
    assert db.get(UploadSession, upload_id) is None
    assert not storage.local_path(uploads.part_key(upload_id)).exists()


# --- conversions --------------------------------------------------------------------------------

def test_lists_running_waiting_and_failed_jobs(client, admin, db):
    match = make_match(db)
    video = make_ready_video(db, match)
    video.label, video.created_by = "Całość", admin[1].id
    queued = make_ready_video(db, match)
    queued.label = "Druga połowa"
    clip = Clip(match_id=match.id, video_id=video.id, time_sec=125, status="new", author_id=admin[1].id)
    db.add(clip)
    db.commit()
    add_job(db, video, status="running", progress=0.42, minutes_ago=3)
    add_job(db, queued, status="pending", minutes_ago=2)
    cut = add_job(db, video, "cut", "pending", minutes_ago=1)
    cut.video_id, cut.clip_id = None, clip.id
    long_error = "ffmpeg: " + "x" * 400
    broken = make_ready_video(db, match)
    broken.label = "Zepsute"
    add_job(db, broken, status="error", error=long_error, minutes_ago=60)
    add_job(db, broken, status="error", error="stary błąd", minutes_ago=60 * 24 * 8)
    db.commit()
    page = client.get("/admin/activity").text
    assert "Kolejka konwersji jest pusta." not in page and "Brak błędów konwersji." not in page
    assert "42%" in page and "Druga połowa" in page and "Klip z 2:05" in page
    assert page.index("w toku") < page.index("czeka") and f"/matches/{match.id}" in page
    assert admin[1].name in page
    assert "Zepsute" in page and "stary błąd" not in page
    assert long_error not in page and ("ffmpeg: " + "x" * 191 + "…") in page
    running, waiting = activity.queue(db, utcnow())
    assert [r.percent for r in running] == [42]
    assert [r.kind for r in waiting] == ["Cięcie klipu", "Konwersja"]  # cuts first, as the worker takes them


def test_worker_state_uses_the_heartbeat(client, db):
    assert "brak sygnału" in client.get("/admin/activity").text
    health.record_heartbeat(db)
    assert 'id="a-worker"><span class="badge ready">działa' in client.get("/admin/activity").text
    health.record_heartbeat(db, utcnow() - timedelta(seconds=config.HEALTH_WORKER_STALE_SECONDS + 60))
    assert "nie odpowiada" in client.get("/admin/activity").text


