"""JSON side of the admin tabs "Dziennik" and "Trwające" and of the upload rejections for the Vue app."""
from datetime import timedelta

import pytest
from sqlalchemy import select

from app import activity, config
from app.models import UploadRejection, UploadSession
from app.timeutil import to_local, utcnow
from tests.helpers import make_match, make_ready_video, make_upload
from tests.test_activity import add_job
from tests.test_audit import add_event, events

JSON = {"Accept": "application/json"}


# ---------- access ----------

@pytest.mark.parametrize("path", ["/admin/audit", "/admin/activity"])
def test_log_tabs_are_for_administrators_only(make_client, anon_client, path):
    admin, _ = make_client("admin")
    assert admin.get(path, headers=JSON).status_code == 200
    assert admin.get(path, headers=JSON).headers["Cache-Control"] == "no-store"
    for role in ("coach", "referee"):
        other, _ = make_client(role)
        assert other.get(path, headers=JSON).status_code == 403
    assert anon_client.get(path, headers=JSON).status_code == 401


def test_admin_home_lists_the_tabs_each_role_may_open(make_client):
    expected = {
        "admin": ["users", "categories", "sheet-elements", "leagues", "tags", "retention", "activity", "audit"],
        "coach": ["categories", "sheet-elements", "leagues", "tags"],
    }
    for role, ids in expected.items():
        client, _ = make_client(role)
        data = client.get("/admin", headers=JSON).json()
        assert [s["id"] for s in data["sections"]] == ids and "classic" not in data
        labels = {s["id"]: s["label"] for s in data["sections"]}
        assert labels.get("activity", "Trwające") == "Trwające" and labels.get("audit", "Dziennik") == "Dziennik"
    referee, _ = make_client("referee")
    assert referee.get("/admin", headers=JSON).status_code == 403


# ---------- Dziennik ----------

def test_audit_json_lists_newest_first_with_polish_targets(client, db):
    add_event(db, created_at=utcnow() - timedelta(hours=2), label="Starsze", target="match 5", user_label="Anna (a@x.pl)")
    add_event(db, label="Nowsze", target="clip 7, comment 2", status_code=403, ip="10.0.0.1")
    data = client.get("/admin/audit", headers=JSON).json()
    assert [row["label"] for row in data["items"]] == ["Nowsze", "Starsze"]
    newer, older = data["items"]
    assert newer["target"] == "klip 7, komentarz 2" and newer["status"] == 403 and newer["ip"] == "10.0.0.1"
    assert newer["user"] == "" and older["user"] == "Anna (a@x.pl)" and older["user_deleted"] is True
    assert older["target"] == "mecz 5" and len(older["time"]) == len("01.01.2026 12:00:00")
    assert (data["page"], data["pages"], data["total"], data["keep_days"]) == (1, 1, 2, config.AUDIT_KEEP_DAYS)


def test_audit_json_filters_match_the_classic_ones(client, admin, db, make_client):
    _, other = make_client("coach", name="Celina Trener")
    add_event(db, user_id=admin[1].id, action="match.create", label="A")
    add_event(db, user_id=other.id, action="clip.delete", label="B")
    add_event(db, user_id=other.id, action="clip.delete", label="C", status_code=500)
    add_event(db, action="match.create", label="D", created_at=utcnow() - timedelta(days=3))
    add_event(db, action="match.create", label="E", created_at=utcnow() - timedelta(days=20))

    def shown(query):
        return {row["label"] for row in client.get(f"/admin/audit?{query}", headers=JSON).json()["items"]}

    assert shown("") == set("ABCDE")
    assert shown(f"user={other.id}") == {"B", "C"}
    assert shown("action=clip.delete") == {"B", "C"}
    assert shown("errors=1") == {"C"}
    assert shown("period=24h") == {"A", "B", "C"} and shown("period=7d") == {"A", "B", "C", "D"}
    day = to_local(utcnow() - timedelta(days=3)).date()
    assert shown(f"date_from={day}&date_to={day}") == {"D"} and shown(f"date_to={day}") == {"D", "E"}
    assert shown("period=7d&date_from=2000-01-01&date_to=2000-01-02") == {"A", "B", "C", "D"}  # a period wins
    assert shown(f"user={other.id}&errors=1&action=clip.delete") == {"C"}
    assert shown("user=abc&period=zzz&date_from=nie-data") == set("ABCDE")
    data = client.get(f"/admin/audit?user={other.id}&errors=1&period=7d&date_from=2026-01-01", headers=JSON).json()
    assert data["filters"] == {"user": str(other.id), "action": "", "errors": True, "period": "7d",
                               "date_from": "2026-01-01", "date_to": ""}
    assert client.get("/admin/audit?date_from=nie-data", headers=JSON).json()["notes"] == [
        "Niepoprawna data „od” — filtr pominięty."]


def test_audit_json_options_and_paging(client, db, monkeypatch, make_client):
    _, silent = make_client("referee", name="Cichy Sędzia")
    add_event(db, action="league.update", label="Zmiana ligi", user_id=silent.id)
    data = client.get("/admin/audit", headers=JSON).json()
    assert data["users"] == [{"value": str(silent.id), "label": "Cichy Sędzia"}]
    assert data["actions"] == [{"value": "league.update", "label": "Zmiana ligi"}]
    assert [p["value"] for p in data["periods"]] == ["24h", "7d", "30d"]
    monkeypatch.setattr(config, "AUDIT_PAGE_SIZE", 2)
    for n in range(5):
        add_event(db, label=f"Wpis {n}", status_code=500, created_at=utcnow() - timedelta(minutes=n))
    first = client.get("/admin/audit?errors=1", headers=JSON).json()
    assert [r["label"] for r in first["items"]] == ["Wpis 0", "Wpis 1"] and (first["pages"], first["total"]) == (3, 5)
    last = client.get("/admin/audit?errors=1&page=99", headers=JSON).json()
    assert last["page"] == 3 and [r["label"] for r in last["items"]] == ["Wpis 4"]


# ---------- Trwające ----------

def test_activity_json_empty_state(client, db, disk_room):
    data = client.get("/admin/activity", headers=JSON).json()
    assert data["uploads"] == [] and data["jobs"] == [] and data["failures"] == []
    assert data["room"] == {"free": 100_000, "reserved": 0, "acceptable": max(
        0, 100_000 - config.DISK_SAFETY_BYTES - config.DRAFT_RESERVE_BYTES)}
    assert data["worker"]["state"] in ("ok", "stale", "missing") and data["worker"]["label"]
    assert data["idle_minutes"] == config.UPLOAD_IDLE_MINUTES and data["failure_days"] == activity.FAILURE_DAYS


def test_activity_json_lists_uploads_jobs_and_failures(client, admin, db, disk_room):
    match = make_match(db)
    video = make_ready_video(db, match)
    user = admin[1]
    make_upload(db, user, match, size=10_000, offset=2500, silent_minutes=2, running_minutes=10, filename="aktywny.mp4")
    make_upload(db, user, match, size=8000, offset=800, silent_minutes=61, running_minutes=30, filename="bezczynny.mp4")
    make_upload(db, user, match, size=100, offset=100, filename="gotowy.mp4")
    add_job(db, video, status="running", progress=0.4)
    add_job(db, video, status="pending")
    add_job(db, video, status="error", error="x" * 300, minutes_ago=3)
    data = client.get("/admin/activity", headers=JSON).json()
    rows = {row["filename"]: row for row in data["uploads"]}
    assert set(rows) == {"aktywny.mp4", "bezczynny.mp4"}
    active, idle = rows["aktywny.mp4"], rows["bezczynny.mp4"]
    assert (active["percent"], active["idle"], active["user"], active["match_id"]) == (25, False, user.name, match.id)
    assert active["speed"] and active["updated"] == "2 min temu" and active["reserved"] > 0
    assert idle["idle"] is True and idle["reserved"] == 0 and idle["match"] == match.title
    assert len(active["handle"]) == 20 and "id0-" not in active["handle"]  # the opaque handle, never the tus id
    assert [(j["state"], j["percent"]) for j in data["jobs"]] == [("running", 40), ("pending", 0)]
    assert data["jobs"][0]["kind"] == "Konwersja" and data["jobs"][0]["match_id"] == match.id
    (failure,) = data["failures"]
    assert failure["error"] == "x" * 200 + "…" and failure["owner"]


def test_activity_json_names_a_clip_without_a_match_and_links_no_match(client, admin, db, disk_room):
    from tests.helpers import make_standalone_clip
    clip = make_standalone_clip(db, admin[1], cut=False)
    add_job(db, clip.video, status="running", progress=0.5)
    data = client.get("/admin/activity", headers=JSON).json()
    assert data["jobs"][0]["match_id"] is None and "Klip bez meczu" in data["jobs"][0]["match"]


def test_admin_cancels_an_upload_by_its_handle_with_json(client, admin, db, disk_room):
    match = make_match(db)
    up = make_upload(db, admin[1], match, size=10_000, offset=2500, filename="ten.mp4", upload_id="tusid-" + "b" * 20)
    tus_id, handle = up.id, activity.handle(up.id)
    unknown = client.post("/admin/activity/uploads/cancel", data={"upload_id": tus_id}, headers=JSON)
    assert unknown.status_code == 200 and "już się zakończyło" in unknown.json()["notice"]  # the tus id is no handle
    assert db.get(UploadSession, tus_id) is not None
    done = client.post("/admin/activity/uploads/cancel", data={"upload_id": handle}, headers=JSON)
    assert done.status_code == 200 and done.json()["target"] == "/admin/activity"
    assert "Przerwano wgrywanie pliku „ten.mp4”" in done.json()["notice"]
    db.expire_all()
    assert db.get(UploadSession, tus_id) is None
    last = events(db)[-1]
    assert (last.action, last.target) == ("upload.admin_cancel", f"match {match.id}, user {admin[1].id}")
    assert tus_id not in str([(e.label, e.target) for e in events(db)])


def test_cancelling_an_upload_needs_the_admin_role_and_csrf(make_client, anon_client, db, disk_room):
    admin_client, admin_user = make_client("admin")
    match = make_match(db)
    up = make_upload(db, admin_user, match, size=10_000, offset=10)
    tus_id = up.id
    data = {"upload_id": activity.handle(tus_id)}
    for role in ("coach", "referee"):
        other, _ = make_client(role)
        assert other.post("/admin/activity/uploads/cancel", data=data, headers=JSON).status_code == 403
    assert anon_client.post("/admin/activity/uploads/cancel", data=data, headers=JSON).status_code == 401
    admin_client.headers["X-CSRF-Token"] = "zly"
    assert admin_client.post("/admin/activity/uploads/cancel", data=data, headers=JSON).status_code == 403
    db.expire_all()
    assert db.get(UploadSession, tus_id) is not None


# ---------- upload rejections ----------

def rejections(db, n=3):
    db.add_all(UploadRejection(created_at=utcnow(), filename=f"plik{i}.mp4", size_bytes=10, free_bytes=1) for i in range(n))
    db.commit()
    return [r.id for r in db.scalars(select(UploadRejection).order_by(UploadRejection.id))]


def test_retention_json_lists_rejections_and_the_warning_window(client, db):
    first, *_ = rejections(db)
    data = client.get("/admin/retention", headers=JSON).json()
    assert data["warn_days"] == config.REJECTION_WARN_DAYS
    assert {r["id"] for r in data["rejections"]} >= {first} and len(data["rejections"]) == 3
    assert data["rejections"][0].keys() >= {"id", "date", "name", "filename", "size", "free"}
    assert client.get("/admin", headers=JSON).json()["rejected"] == 3


def test_deleting_and_clearing_rejections_answer_json_and_are_audited(client, db):
    first, second, third = rejections(db)
    one = client.post(f"/admin/retention/rejections/{first}/delete", headers=JSON)
    assert one.status_code == 200 and one.json() == {"notice": "Usunięto wpis o odrzuconym uploadzie.", "target": "/admin/retention"}
    assert events(db)[-1].action == "rejection.delete"
    assert client.post(f"/admin/retention/rejections/{first}/delete", headers=JSON).status_code == 404
    cleared = client.post("/admin/retention/rejections/clear", headers=JSON)
    assert cleared.json()["notice"] == "Wyczyszczono listę odrzuconych uploadów (2)."
    assert events(db)[-1].action == "rejection.clear"
    assert client.get("/admin/retention", headers=JSON).json()["rejections"] == []
    assert client.get("/admin", headers=JSON).json()["rejected"] == 0
    assert {second, third}.isdisjoint({r["id"] for r in client.get("/admin/retention", headers=JSON).json()["rejections"]})


def test_rejection_actions_need_the_admin_role_and_csrf(make_client, anon_client, db):
    (rid,) = rejections(db, 1)
    admin_client, _ = make_client("admin")
    admin_client.headers["X-CSRF-Token"] = "zly"
    assert admin_client.post(f"/admin/retention/rejections/{rid}/delete", headers=JSON).status_code == 403
    assert admin_client.post("/admin/retention/rejections/clear", headers=JSON).status_code == 403
    for role in ("coach", "referee"):
        other, _ = make_client(role)
        assert other.post(f"/admin/retention/rejections/{rid}/delete", headers=JSON).status_code == 403
        assert other.post("/admin/retention/rejections/clear", headers=JSON).status_code == 403
    coach, _ = make_client("coach")
    assert coach.get("/admin", headers=JSON).json()["rejected"] == 0  # the warning is for those who may act on it
    assert anon_client.post("/admin/retention/rejections/clear", headers=JSON).status_code == 401
    db.rollback()
    assert db.query(UploadRejection).count() == 1
