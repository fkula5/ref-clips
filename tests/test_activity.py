import fcntl
from datetime import datetime, timedelta

import pytest

from app import activity, config, health, uploads
from app.db import SessionLocal
from app.models import AuditEvent, Clip, Job, UploadSession
from app.routers import uploads as uploads_router
from app.storage import storage
from app.timeutil import to_local, utcnow
from tests.helpers import JSON, make_match, make_ready_video, make_upload, tus_create, tus_patch

NOW = datetime(2026, 11, 20, 12, 0, 0)


def add_job(db, video, type_="transcode", status="pending", progress=0.0, error=None, minutes_ago=5, **kw):
    when = utcnow() - timedelta(minutes=minutes_ago)
    job = Job(type=type_, status=status, progress=progress, error=error, video_id=video.id, created_at=when,
              started_at=when if status != "pending" else None,
              finished_at=when if status in ("done", "error") else None, **kw)
    db.add(job)
    db.commit()
    return job


def snapshot(client) -> dict:
    r = client.get("/admin/activity", headers=JSON)
    assert r.status_code == 200
    return r.json()


# --- access -------------------------------------------------------------------------------------

def test_tab_is_for_administrators_only(make_client, anon_client, db):
    admin_client, _ = make_client("admin")
    assert snapshot(admin_client)["uploads"] == []
    for role in ("coach", "referee"):
        other, _ = make_client(role)
        assert other.get("/admin/activity", headers=JSON).status_code == 403
    coach, _ = make_client("coach")
    assert "activity" not in [s["id"] for s in coach.get("/admin", headers=JSON).json()["sections"]]
    assert anon_client.get("/admin/activity", headers=JSON, follow_redirects=False).status_code == 401


# --- uploads ------------------------------------------------------------------------------------

def test_lists_uploads_with_progress_speed_and_state(client, admin, db, disk_room):
    match = make_match(db)
    user = admin[1]
    active = make_upload(db, user, match, size=10_000, offset=2500, silent_minutes=2, running_minutes=10,
                        filename="aktywny.mp4")
    other = make_upload(db, user, match, size=8000, offset=800, silent_minutes=61, running_minutes=30,
                       filename="bezczynny.mp4")
    done = make_upload(db, user, match, size=100, offset=100, filename="gotowy.mp4")
    page = snapshot(client)
    shown = {row["filename"]: row for row in page["uploads"]}
    assert set(shown) == {"aktywny.mp4", "bezczynny.mp4"}
    rows = {r.filename: r for r in activity.running_uploads(db, utcnow())}
    assert rows["aktywny.mp4"].percent == 25 and not rows["aktywny.mp4"].idle
    assert rows["aktywny.mp4"].reserved == 10_000 + 1000 - 2500
    assert rows["aktywny.mp4"].speed == pytest.approx(2500 / (10 * 60))
    assert rows["bezczynny.mp4"].idle and rows["bezczynny.mp4"].reserved == 0
    assert (shown["aktywny.mp4"]["percent"], shown["bezczynny.mp4"]["percent"]) == (25, 10)
    assert shown["aktywny.mp4"]["updated"] == "2 min temu"
    assert shown["aktywny.mp4"]["idle"] is False and shown["bezczynny.mp4"]["idle"] is True
    assert shown["aktywny.mp4"]["match_id"] == match.id and shown["aktywny.mp4"]["user"] == admin[1].name
    expires = uploads.expires_at(other)
    assert to_local(expires).strftime("%d.%m.") in shown["bezczynny.mp4"]["expires"]
    for secret in (active.id, other.id, done.id):
        assert secret not in str(page)


def test_speed_is_empty_for_a_fresh_upload(client, admin, db, disk_room):
    match = make_match(db)
    make_upload(db, admin[1], match, offset=0)
    make_upload(db, admin[1], match, offset=500, running_minutes=0.01, filename="chwila.mp4")
    assert [r.speed for r in activity.running_uploads(db, utcnow())] == [None, None]


# --- admin cancel -------------------------------------------------------------------------------

def cancel(client, db, up, **kw):
    return client.post("/admin/activity/uploads/cancel", data={"upload_id": activity.handle(up.id)},
                       headers=JSON, follow_redirects=False, **kw)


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
    assert response.status_code == 200 and response.json()["target"] == "/admin/activity"
    db.expire_all()
    assert db.get(UploadSession, up_id) is None and not path.exists()
    assert uploads.reserved_bytes(db) == 0
    assert "Przerwano wgrywanie pliku „duzy.mp4” (Ewa Trener)" in response.json()["notice"]
    assert snapshot(client)["uploads"] == []
    event = db.query(AuditEvent).filter_by(action="upload.admin_cancel").one()
    assert event.user_id == admin[1].id and event.status_code == 200
    assert event.label == "Przerwanie wgrywania nagrania przez administratora"
    assert event.target == f"match {match.id}, user {owner.id}"
    assert up_id not in " ".join(str(v) for v in (event.target, event.label))


def test_cancelled_upload_ends_for_its_owner_with_404_and_can_restart(make_client, client, db, disk_room):
    owner, user = make_client("coach")
    match = make_match(db)
    url = tus_create(owner, match.id, 4000).headers["Location"]
    assert tus_patch(owner, url, 0, b"x" * 1000).status_code == 204
    up = db.get(UploadSession, url.rsplit("/", 1)[1])
    assert cancel(client, db, up).status_code == 200
    assert tus_patch(owner, url, 1000, b"x" * 10).status_code == 404
    assert tus_create(owner, match.id, 4000).status_code == 201


def test_cancel_needs_csrf_and_an_administrator(client, make_client, db, disk_room):
    match = make_match(db)
    coach, coach_user = make_client("coach")
    up = make_upload(db, coach_user, match)
    no_token = client.post("/admin/activity/uploads/cancel", data={"upload_id": activity.handle(up.id)},
                           headers={**JSON, "X-CSRF-Token": ""})
    assert no_token.status_code == 403
    assert coach.post("/admin/activity/uploads/cancel", headers=JSON,
                      data={"upload_id": activity.handle(up.id)}).status_code == 403
    # the raw tus id is not accepted, only the page's handle
    raw = client.post("/admin/activity/uploads/cancel", data={"upload_id": up.id}, headers=JSON)
    assert raw.status_code == 200 and "już się zakończyło" in raw.json()["notice"]
    db.expire_all()
    assert db.get(UploadSession, up.id) is not None


def test_cancelling_a_vanished_upload_is_not_an_error(client, admin, db, disk_room):
    match = make_match(db)
    up = make_upload(db, admin[1], match)
    assert cancel(client, db, up).status_code == 200
    again = cancel(client, db, up)
    assert again.status_code == 200
    assert "już się zakończyło albo zostało przerwane" in again.json()["notice"]


def test_cancel_works_while_a_patch_holds_the_file_lock(client, admin, db, disk_room):
    match = make_match(db)
    up = make_upload(db, admin[1], match, offset=100)
    up_id = up.id
    holder = storage.open_update(uploads.part_key(up.id))
    fcntl.flock(holder, fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        assert cancel(client, db, up).status_code == 200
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
    data = snapshot(client)
    assert len(data["jobs"]) == 3 and len(data["failures"]) == 1
    states = [(job["state"], job["name"]) for job in data["jobs"]]
    assert states[0][0] == "running" and {name for _, name in states} >= {"Druga połowa"}
    assert data["jobs"][0]["percent"] == 42 and data["jobs"][0]["match_id"] == match.id
    assert admin[1].name in {job["owner"] for job in data["jobs"]}
    assert any("Klip z 2:05" in job["name"] for job in data["jobs"])
    (failure,) = data["failures"]
    assert failure["name"] == "Zepsute" and "stary błąd" not in str(data)
    assert long_error not in str(data) and failure["error"] == long_error[:200] + "…"
    running, waiting = activity.queue(db, utcnow())
    assert [r.percent for r in running] == [42]
    assert [r.kind for r in waiting] == ["Cięcie klipu", "Konwersja"]  # cuts first, as the worker takes them


def test_worker_state_uses_the_heartbeat(client, db):
    assert snapshot(client)["worker"] == {"state": "missing", "label": "brak sygnału"}
    health.record_heartbeat(db)
    assert snapshot(client)["worker"] == {"state": "ok", "label": "działa"}
    health.record_heartbeat(db, utcnow() - timedelta(seconds=config.HEALTH_WORKER_STALE_SECONDS + 60))
    assert snapshot(client)["worker"] == {"state": "stale", "label": "nie odpowiada"}
