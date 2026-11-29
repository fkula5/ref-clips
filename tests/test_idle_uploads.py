from datetime import datetime, timedelta

from app import config, disk, uploads
from app.models import UploadRejection, UploadSession
from app.timeutil import utcnow
from tests.helpers import make_match, make_upload, tus_create, tus_patch

NOW = datetime(2026, 11, 20, 12, 0, 0)


# --- idle reservations --------------------------------------------------------------------------

def test_active_upload_reserves_idle_one_does_not(admin, db, disk_room):
    match = make_match(db)
    make_upload(db, admin[1], match, size=10_000, offset=2000, silent_minutes=5)
    assert uploads.reserved_bytes(db) == 9000
    other = make_upload(db, admin[1], match, size=5000, offset=0, silent_minutes=120)
    assert uploads.reserved_bytes(db) == 9000
    other.updated_at = utcnow()
    db.commit()
    assert uploads.reserved_bytes(db) == 9000 + 6000


def test_idle_boundary(admin, db, disk_room, monkeypatch):
    monkeypatch.setattr(uploads, "utcnow", lambda: NOW)
    match = make_match(db)
    up = make_upload(db, admin[1], match, size=1000, offset=0, reserved=1000)
    up.updated_at = NOW - timedelta(minutes=60)
    db.commit()
    assert not uploads.is_idle(up) and uploads.reserved_bytes(db) == 1000  # exactly at the limit: still active
    up.updated_at = NOW - timedelta(minutes=60, seconds=1)
    db.commit()
    assert uploads.is_idle(up) and uploads.reserved_bytes(db) == 0


def test_idle_minutes_is_configurable(admin, db, disk_room, monkeypatch):
    match = make_match(db)
    make_upload(db, admin[1], match, size=1000, reserved=1000, silent_minutes=10)
    assert uploads.reserved_bytes(db) == 1000
    monkeypatch.setattr(config, "UPLOAD_IDLE_MINUTES", 5)
    assert uploads.reserved_bytes(db) == 0


def test_idle_upload_does_not_block_check_space_or_acceptable_bytes(client, admin, make_client, db, disk_room):
    match = make_match(db)
    _, other = make_client("coach")
    make_upload(db, other, match, size=20_000, offset=500, silent_minutes=61)
    disk_room(9000)
    assert uploads.acceptable_bytes(db) == 9000 - 1000 - 500
    assert tus_create(client, match.id, 7501).status_code == 507
    assert tus_create(client, match.id, 7500).status_code == 201
    up = db.query(UploadSession).filter(UploadSession.user_id == other.id).one()
    up.updated_at = utcnow()  # the same upload, but active: its reservation counts again
    db.commit()
    assert uploads.acceptable_bytes(db) == 0


def test_own_idle_upload_is_not_subtracted_twice(admin, db, disk_room):
    match = make_match(db)
    make_upload(db, admin[1], match, size=10_000, offset=1000, silent_minutes=90)
    disk_room(20_000)
    assert uploads.acceptable_bytes(db, admin[1]) == 20_000 + 1000 - 1000 - 500
    assert uploads.acceptable_bytes(db) == 20_000 - 1000 - 500


def test_disk_numbers_leave_idle_out_of_reserved_but_keep_partial_bytes(admin, db, disk_room):
    match = make_match(db)
    make_upload(db, admin[1], match, size=10_000, offset=700, silent_minutes=90)
    usage = disk.usage(db)
    assert usage.reserved == 0 and usage.partial == 700
    assert usage.acceptable == 100_000 - 1000 - 500
    assert disk.room(db).acceptable == usage.acceptable


def test_retention_page_explains_idle_uploads(client, db):
    page = client.get("/admin/retention").text
    assert "bezczynne dłużej niż 60 min nie blokują miejsca" in page


# --- resuming an idle upload --------------------------------------------------------------------

def test_resume_of_idle_upload_without_room_fails_clearly_and_is_recorded(make_client, db, disk_room):
    owner, user = make_client("coach")
    other, _ = make_client("coach")
    match = make_match(db)
    disk_room(30_000)
    url = tus_create(owner, match.id, 10_000).headers["Location"]
    assert tus_patch(owner, url, 0, b"x" * 1000).status_code == 204
    up = db.get(UploadSession, url.rsplit("/", 1)[1])
    up.updated_at = utcnow() - timedelta(minutes=61)
    db.commit()
    disk_room(12_000)  # others filled the disk meanwhile
    assert uploads.reserved_bytes(db) == 0
    assert tus_create(other, match.id, 9000).status_code == 201  # idle reservation did not block them
    disk_room(8000)
    response = tus_patch(owner, url, 1000, b"x" * 1000)
    assert response.status_code == 507 and response.json()["detail"] == uploads.NO_SPACE_MESSAGE
    db.expire_all()
    assert db.get(UploadSession, up.id).offset_bytes == 1000
    rejection = db.query(UploadRejection).one()
    assert rejection.user_id == user.id and rejection.size_bytes == 10_000


def test_resume_of_idle_upload_with_room_takes_the_reservation_back(make_client, db, disk_room):
    owner, _ = make_client("coach")
    match = make_match(db)
    url = tus_create(owner, match.id, 10_000).headers["Location"]
    tus_patch(owner, url, 0, b"x" * 1000)
    up = db.get(UploadSession, url.rsplit("/", 1)[1])
    up.updated_at = utcnow() - timedelta(minutes=61)
    db.commit()
    assert uploads.reserved_bytes(db) == 0
    assert tus_patch(owner, url, 1000, b"x" * 500).status_code == 204
    db.expire_all()
    assert not uploads.is_idle(db.get(UploadSession, up.id))
    assert uploads.reserved_bytes(db) == 10_000 + 1000 - 1500


def test_resume_of_an_active_upload_is_not_rechecked(make_client, db, disk_room):
    owner, _ = make_client("coach")
    match = make_match(db)
    url = tus_create(owner, match.id, 10_000).headers["Location"]
    tus_patch(owner, url, 0, b"x" * 1000)
    disk_room(0)  # nothing free, but its own reservation is already counted
    assert tus_patch(owner, url, 1000, b"x" * 100).status_code == 204
    assert db.query(UploadRejection).count() == 0


def test_resume_of_idle_upload_races_are_closed_by_touching_updated_at(make_client, db, disk_room):
    a, _ = make_client("coach")
    b, _ = make_client("coach")
    match = make_match(db)
    url_a = tus_create(a, match.id, 6000).headers["Location"]
    url_b = tus_create(b, match.id, 6000).headers["Location"]
    for url in (url_a, url_b):
        up = db.get(UploadSession, url.rsplit("/", 1)[1])
        up.updated_at = utcnow() - timedelta(minutes=120)
    db.commit()
    disk_room(6000 + 1000 + 500)  # room for exactly one of them
    assert tus_patch(a, url_a, 0, b"x" * 10).status_code == 204
    assert tus_patch(b, url_b, 0, b"x" * 10).status_code == 507


def test_cleanup_still_removes_after_stale_hours(admin, db, disk_room):
    match = make_match(db)
    old = make_upload(db, admin[1], match, silent_minutes=config.UPLOAD_STALE_HOURS * 60 + 1)
    young_idle = make_upload(db, admin[1], match, silent_minutes=120)
    assert uploads.cleanup_stale(db) == 1
    assert db.get(UploadSession, old.id) is None and db.get(UploadSession, young_idle.id) is not None
