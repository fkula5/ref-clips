from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import accounts, audit, audit_log, config, uploads, worker
from app.db import SessionLocal
from app.main import app
from app.models import AuditEvent, UploadRejection, User
from app.timeutil import to_local, utcnow
from tests.helpers import JSON, anon_csrf_headers, api_login, make_match, make_user, tus_create, tus_patch, tus_upload
from tests.test_share import link_to, world  # noqa: F401 (fixture)


def events(db, **where) -> list[AuditEvent]:
    db.rollback()  # end the read snapshot so rows written by another session are visible
    query = select(AuditEvent).order_by(AuditEvent.id)
    for key, value in where.items():
        query = query.where(getattr(AuditEvent, key) == value)
    return list(db.scalars(query))


def add_event(db, **fields):
    values = {"created_at": utcnow(), "user_label": "", "action": "match.create", "label": "Dodanie meczu",
              "target": "", "status_code": 303, "ip": "", **fields}
    db.add(AuditEvent(**values))
    db.commit()


def test_mutating_request_is_recorded_with_label_target_and_user(client, admin, db):
    match = make_match(db)
    r = client.post(f"/matches/{match.id}/delete", headers=JSON)
    assert r.status_code == 204
    (event,) = events(db)
    assert (event.action, event.label, event.target) == ("match.delete", "Usunięcie meczu", f"match {match.id}")
    assert event.user_id == admin[1].id and event.status_code == 204
    assert event.user_label == "Admin Testowy (admin@example.com)" and event.ip == "testclient"
    assert abs(event.created_at - utcnow()) < timedelta(seconds=30)


def test_label_comes_from_the_route_template(client, db):
    client.post("/admin/leagues", data={"name": "Liga testowa"}, headers=JSON)
    assert [(e.action, e.label) for e in events(db)] == [("league.create", "Dodanie ligi")]
    assert events(db)[0].target == ""
    client.post("/groups", data={"name": "Grupa A"}, headers=JSON)
    assert events(db)[-1].action == "group.create"


def test_target_of_a_created_object_comes_from_the_redirect_location():
    assert audit._target("/groups", {}, "/groups/5") == "group 5"
    assert audit._target("/matches", {}, "/matches/12?x=1") == "match 12"
    assert audit._target("/matches", {}, "/login") == ""
    assert audit._target("/matches/{match_id}", {"match_id": "3"}, "/matches/9") == "match 3"


JSON = {"Accept": "application/json"}
MATCH_FORM = {"date": "2026-10-28", "level": "II liga", "team_a_name": "Legia", "team_b_name": "Wisła",
              "cc_name": "Anna Nowak", "u1_name": "Ewa Nowak"}


@pytest.mark.parametrize("roles, path, data, action, kind", [
    (("coach",), "/matches", MATCH_FORM, "match.create", "match"),
    (("coach",), "/groups", {"name": "Grupa A"}, "group.create", "group"),
    (("coach",), "/sets", {"name": "Zestaw A"}, "set.create", "set"),
    (("referee",), "/self-assessments/new", {}, "self_assessment.create_external", "self_assessment"),
])
def test_json_create_gives_the_audit_the_new_object(make_client, db, roles, path, data, action, kind):
    user_client, _ = make_client(*roles)
    r = user_client.post(path, data=data, headers=JSON)
    assert r.is_success
    (event,) = events(db, action=action)
    assert event.target == f"{kind} {r.json()['id']}"


def test_json_sheet_create_keeps_the_match_as_target(make_client, db):
    coach, user = make_client("coach")
    match = make_match(db, created_by=user)
    assert coach.post(f"/matches/{match.id}/sheets", headers=JSON).is_success
    (event,) = events(db, action="sheet.create")
    assert event.target == f"match {match.id}"


def test_unknown_mutating_route_falls_back_to_method_and_template(monkeypatch, client, db):
    monkeypatch.delitem(audit.LABELS, ("POST", "/matches/{match_id}/delete"))
    match = make_match(db)
    client.post(f"/matches/{match.id}/delete", headers=JSON)
    event = events(db)[0]
    assert (event.action, event.label) == (audit.OTHER, "POST /matches/{match_id}/delete")


def test_get_pages_are_not_recorded(client, db):
    match = make_match(db)
    for path in ("/api/frontend/matches", f"/api/frontend/matches/{match.id}", "/api/frontend/clips", "/admin/users",
                 "/admin/audit", "/notifications"):
        assert client.get(path, headers=JSON).status_code == 200, path
    assert events(db) == []


def test_unmatched_routes_are_not_recorded(client, anon_client, db):
    assert client.post("/wp-login.php").status_code == 404
    assert anon_client.post("/xmlrpc.php").status_code in (403, 404)
    assert events(db) == []


def test_denied_and_failed_requests_are_recorded_with_their_status(make_client, anon_client, db):
    boss, admin_user = make_client("admin")
    assert boss.post("/admin/leagues/999/delete", headers=JSON).status_code == 404
    coach, user = make_client("coach")
    assert coach.post("/admin/users", data={"name": "x", "email": "x@example.com"}, headers=JSON).status_code == 403
    ref, _ = make_client("referee")
    assert ref.post("/admin/retention/rejections/clear", headers=JSON).status_code == 403
    anon = TestClient(app)
    assert anon.post("/matches/1/delete", headers=JSON).status_code == 401
    got = [(e.action, e.status_code, e.user_id) for e in events(db)]
    assert got == [("league.delete", 404, admin_user.id), ("user.invite", 403, user.id),
                   ("rejection.clear", 403, got[2][2]), ("match.delete", 401, None)]
    assert events(db)[-1].user_label == ""


def test_bad_csrf_is_recorded_for_the_logged_in_user(client, admin, db):
    client.headers["X-CSRF-Token"] = "nope"
    assert client.post("/admin/leagues", data={"name": "Z"}, headers=JSON).status_code == 403
    (event,) = events(db)
    assert event.status_code == 403 and event.user_id == admin[1].id


def test_tus_chunks_are_not_recorded_but_start_cancel_and_finish_are(client, admin, db):
    match = make_match(db)
    data = b"x" * 3000
    tus_upload(client, match.id, data, chunk=1000)
    got = [(e.action, e.target, e.user_id) for e in events(db)]
    assert got[0] == ("upload.start", f"match {match.id}", admin[1].id)
    assert got[1][0] == "upload.finished" and got[1][1].startswith("video ") and got[1][2] == admin[1].id
    assert len(got) == 2

    url = tus_create(client, match.id, 5000, filename="drugi.mp4").headers["Location"]
    tus_patch(client, url, 0, b"y" * 100)
    assert client.delete(url, headers={"Tus-Resumable": "1.0.0"}).status_code == 204
    assert [e.action for e in events(db)][2:] == ["upload.start", "upload.cancel"]
    assert events(db)[-1].target == f"match {match.id}"


def test_head_after_the_last_byte_does_not_log_finish_twice(client, db):
    match = make_match(db)
    url = tus_upload(client, match.id, b"z" * 500)
    client.head(url, headers={"Tus-Resumable": "1.0.0"})
    assert [e.action for e in events(db)].count("upload.finished") == 1


def test_upload_rejected_for_lack_of_space_is_recorded(client, db, monkeypatch):
    from app.storage import storage
    monkeypatch.setattr(storage, "free_bytes", lambda: 10)
    match = make_match(db)
    assert tus_create(client, match.id, 5000).status_code == 507
    (event,) = events(db)
    assert (event.action, event.status_code, event.target) == ("upload.rejected", 507, f"match {match.id}")
    assert "brak miejsca" in event.label


def test_tokens_and_codes_never_reach_the_log(anon_client, db):
    user = make_user(db, ["referee"], email="nowy@example.com", name="Nowy", password=False)
    token = accounts.create_invite(db, user, "activate", None)
    anon_client.get(f"/set-password/{token}", headers=JSON)
    headers = anon_csrf_headers(anon_client)
    bad = anon_client.post("/set-password/zly-token-123", data={"password": "a", "password2": "a"}, headers=headers)
    assert bad.status_code == 410
    ok = anon_client.post(f"/set-password/{token}", data={"password": "tajne-haslo-12345", "password2": "tajne-haslo-12345"},
                          headers=headers)
    assert ok.status_code == 204
    rows = events(db)
    assert [(e.action, e.status_code) for e in rows] == [("auth.password_set", 410), ("auth.password_set", 204)]
    assert rows[0].user_id is None and rows[1].user_id == user.id
    everything = " ".join(str(v) for e in rows for v in (e.user_label, e.action, e.label, e.target, e.ip))
    assert token not in everything and "zly-token-123" not in everything and "tajne-haslo" not in everything


def test_share_codes_are_not_a_target():
    target = audit._target("/s/{code}/clips/{position}/download", {"code": "SEKRETNYKOD", "position": "1"}, None)
    assert target == ""
    assert audit._target("/clips/{clip_id}/ratings/{rating_id}/edit", {"clip_id": "4", "rating_id": "9"}, None) == "clip 4, rating 9"
    assert audit._target("/matches/{match_id}", {"match_id": "abc"}, None) == ""


def test_downloads_are_logged_without_the_share_code(world, anon_client, db):
    one, two = world.clip(t=10), world.clip(t=20)
    _, single = link_to(world, one)
    _, multi = link_to(world, one, two)
    assert anon_client.get(f"/s/{single}/clips/1/file").status_code == 200  # streaming, not a download
    assert anon_client.get(f"/s/{single}/clips/1/download").status_code == 200
    assert anon_client.get(f"/s/{multi}/zip").status_code == 200
    assert anon_client.get(f"/s/{single}/zip").status_code == 404  # failed downloads are not logged
    assert world.coach.get(f"/clips/{one.id}/download").status_code == 200
    rows = events(db)
    assert [(e.action, e.user_id, e.target) for e in rows] == [
        ("download.shared_clip", None, ""), ("download.shared_zip", None, ""),
        ("download.clip", world.coach_user.id, f"clip {one.id}")]
    assert single not in str([(e.label, e.target) for e in rows]) and multi not in str([(e.label, e.target) for e in rows])


def test_failed_login_is_recorded_without_the_password(anon_client, db):
    make_user(db, ["referee"], email="jan@example.com", name="Jan")
    r = api_login(anon_client, "Jan@Example.com", password="zle-haslo-98765")
    assert r.status_code == 401
    (event,) = events(db)
    assert (event.action, event.label, event.status_code) == ("auth.login_failed", "Nieudane logowanie", 401)
    assert event.target == "email jan@example.com" and event.user_id is None
    assert "zle-haslo" not in " ".join(str(v) for v in (event.target, event.label, event.user_label, event.action))


def test_a_password_typed_in_the_email_field_is_not_kept(anon_client, db):
    assert api_login(anon_client, "tajne-haslo-12345").status_code == 401
    (event,) = events(db)
    assert event.target == "email (niepoprawny)" and "tajne" not in event.target


def test_login_logout_and_password_reset_request_are_recorded(anon_client, db):
    user = make_user(db, ["referee"], email="jan@example.com", name="Jan Kowalski")
    assert api_login(anon_client, "jan@example.com").status_code == 200
    login = events(db)[-1]
    assert (login.action, login.user_id, login.status_code, login.target) == ("auth.login", user.id, 200, "")
    assert login.user_label == "Jan Kowalski (jan@example.com)"
    csrf = accounts.get_session(db, anon_client.cookies.get(config.SESSION_COOKIE)).csrf_token
    assert anon_client.post("/api/frontend/logout", headers={**JSON, "X-CSRF-Token": csrf}).status_code == 204
    assert events(db)[-1].action == "auth.logout" and events(db)[-1].user_id == user.id

    other = TestClient(app)
    assert other.post("/forgot-password", data={"email": "Jan@example.com"}, headers=anon_csrf_headers(other)).status_code == 200
    reset = events(db)[-1]
    assert (reset.action, reset.target, reset.user_id) == ("auth.reset_request", "email jan@example.com", None)


def test_event_survives_user_deletion_and_keeps_the_label(db, make_client):
    _, user = make_client("coach", name="Ewa Trener", email="ewa@example.com")
    audit.record(user_id=user.id, action="x.y", label="Coś", target="match 1", status_code=200, ip="1.2.3.4")
    db.rollback()
    db.delete(db.get(User, user.id))
    db.commit()
    (event,) = events(db)
    assert event.user_id is None and event.user_label == "Ewa Trener (ewa@example.com)"


def test_record_masks_tokens_in_a_path_like_target(db):
    audit.record(user_id=None, action="x", label="x", target="/set-password/SEKRET")
    assert "SEKRET" not in events(db)[0].target


def test_writing_failure_never_breaks_the_request(client, db, monkeypatch, caplog):
    def boom():
        raise RuntimeError("db down")
    monkeypatch.setattr(audit, "SessionLocal", boom)
    match = make_match(db)
    assert client.post(f"/matches/{match.id}/delete", headers=JSON).status_code == 204
    assert events(db) == []
    assert "dziennika aktywności" in caplog.text


def test_prune_removes_only_entries_past_the_retention(db):
    add_event(db, created_at=utcnow() - timedelta(days=config.AUDIT_KEEP_DAYS + 1))
    add_event(db, created_at=utcnow() - timedelta(days=config.AUDIT_KEEP_DAYS - 1))
    assert audit.prune(db) == 1
    assert len(events(db)) == 1


def test_worker_maintenance_prunes_the_log(db):
    add_event(db, created_at=utcnow() - timedelta(days=config.AUDIT_KEEP_DAYS + 5))
    worker.run_maintenance()
    assert events(db) == []


@pytest.mark.filterwarnings("ignore:Duplicate Operation ID")
def test_every_mutating_route_has_a_label_or_is_skipped_on_purpose():
    unlabeled = []
    for path, methods in app.openapi()["paths"].items():
        for method in methods:
            key = (method.upper(), path)
            if method.upper() in audit.MUTATING and key not in audit.LABELS and key not in audit.SKIPPED:
                unlabeled.append(key)
    assert unlabeled == []
    assert set(audit.LABELS).isdisjoint(audit.SKIPPED)


def test_one_action_has_one_title():
    titles: dict[str, set[str]] = {}
    for action, label in (*audit.LABELS.values(), *audit.DOWNLOADS.values()):
        titles.setdefault(action, set()).add(label)
    assert {a: t for a, t in titles.items() if len(t) > 1} == {}


# --- admin tab --------------------------------------------------------------------------------
# Access, listing, filters, paging and options of the tab: tests/test_frontend_admin_logs.py.

def test_audit_date_range_uses_local_days(client, db, monkeypatch):
    monkeypatch.setattr(config, "TIMEZONE", "Europe/Warsaw")
    add_event(db, label="Po północy", created_at=__import__("datetime").datetime(2026, 1, 10, 23, 30))  # 00:30 on the 11th

    def shown(day):
        items = client.get(f"/admin/audit?date_from={day}&date_to={day}", headers=JSON).json()["items"]
        return [row["label"] for row in items]

    assert shown("2026-01-11") == ["Po północy"]
    assert shown("2026-01-10") == []
    assert audit_log.parse_filters({"page": "x"}).page == 1


# --- deleting upload rejections ----------------------------------------------------------------

def rejections(db, n=3):
    db.add_all(UploadRejection(created_at=utcnow(), filename=f"plik{i}.mp4", size_bytes=10, free_bytes=1) for i in range(n))
    db.commit()
    return [r.id for r in db.scalars(select(UploadRejection).order_by(UploadRejection.id))]


def rejected_filenames(client):
    return [row["filename"] for row in client.get("/admin/retention", headers=JSON).json()["rejections"]]


def test_delete_single_rejection_with_notice_and_audit_entry(client, db):
    first, second, third = rejections(db)
    assert sorted(rejected_filenames(client)) == ["plik0.mp4", "plik1.mp4", "plik2.mp4"]
    r = client.post(f"/admin/retention/rejections/{first}/delete", headers=JSON)
    assert r.json() == {"notice": "Usunięto wpis o odrzuconym uploadzie.", "target": "/admin/retention"}
    assert "plik0.mp4" not in rejected_filenames(client)
    db.rollback()
    assert [x.id for x in db.scalars(select(UploadRejection).order_by(UploadRejection.id))] == [second, third]
    event = events(db)[-1]
    assert (event.action, event.target, event.status_code) == ("rejection.delete", f"rejection {first}", 200)
    assert client.post(f"/admin/retention/rejections/{first}/delete", headers=JSON).status_code == 404


def test_clear_all_rejections_empties_the_list_and_the_admin_count(client, db):
    rejections(db, 4)
    assert client.get("/admin", headers=JSON).json()["rejected"] == 4
    r = client.post("/admin/retention/rejections/clear", headers=JSON)
    assert r.json()["notice"] == "Wyczyszczono listę odrzuconych uploadów (4)."
    assert rejected_filenames(client) == [] and client.get("/admin", headers=JSON).json()["rejected"] == 0
    db.rollback()
    assert db.query(UploadRejection).count() == 0
    assert events(db)[-1].action == "rejection.clear"


def test_deleting_the_last_rejection_removes_the_warning(client, db):
    (only,) = rejections(db, 1)
    client.post(f"/admin/retention/rejections/{only}/delete", headers=JSON)
    assert client.get("/admin", headers=JSON).json()["rejected"] == 0


def test_uploads_helpers_delete_rows(db):
    ids = rejections(db, 2)
    assert uploads.delete_rejection(db, ids[0]) is True and uploads.delete_rejection(db, ids[0]) is False
    assert uploads.clear_rejections(db) == 1
