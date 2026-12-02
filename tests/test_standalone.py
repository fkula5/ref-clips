"""Clips added without a match: the hidden carrier match, the upload flow, permissions and the no-leak guarantees."""
import re
from datetime import timedelta

import pytest
from sqlalchemy import select

from app import config, digest, groups, retention, standalone, uploads, worker
from app.models import (AuditEvent, Clip, GroupMember, Job, Match, Notification, UploadRejection, UploadSession,
                        Video)
from app.storage import storage
from app.timeutil import utcnow
from tests.conftest import needs_ffmpeg
from tests.helpers import category_named, make_match, make_ready_video, make_standalone_clip, tus_create, tus_patch
from tests.test_video import _make_source


def meta(db, **over):
    values = {"standalone": "1", "league": "II liga", "function": "CC", "referee_name": "Jan Kowalski",
              "category_id": category_named(db, "kroki"), "description": "Trening, sytuacja pod koszem"}
    values.update(over)
    return {k: v for k, v in values.items() if v is not None}


def start(client, db, size=1000, filename="klip.mp4", **over):
    return tus_create(client, "", size, filename, **meta(db, **over))


def upload_clip(client, db, data: bytes, **over) -> str:
    r = start(client, db, len(data), **over)
    assert r.status_code == 201, r.text
    url = r.headers["Location"]
    return url if tus_patch(client, url, 0, data).status_code == 204 else pytest.fail("patch failed")


def run_worker(times=2):
    for _ in range(times):
        assert worker.run_once() is True


@pytest.fixture()
def world(db, make_client):
    people = {}
    for key, roles in dict(admin=("admin",), coach=("coach",), coach2=("coach",), referee=("referee",),
                           referee2=("referee",), plain=()).items():
        people[key] = make_client(*roles, name=f"Osoba {key}" if key != "referee" else "Adam Sędzia",
                                  email=f"{key}@example.com")
    return people


def clients(world):
    return {k: v[0] for k, v in world.items()}


def users(world):
    return {k: v[1] for k, v in world.items()}


# --- who may add -------------------------------------------------------------------------------------------

@pytest.mark.parametrize("who,allowed", [("admin", True), ("coach", True), ("referee", True), ("plain", False)])
def test_who_may_add_a_clip_without_a_match(world, db, who, allowed):
    client = world[who][0]
    assert client.get("/clips/new").status_code == (200 if allowed else 403)
    assert start(client, db).status_code == (201 if allowed else 403)
    assert (db.scalar(select(UploadSession)) is not None) is allowed


def test_anonymous_cannot_add(anon_client, db):
    assert anon_client.get("/clips/new", follow_redirects=False).status_code == 303
    assert start(anon_client, db).status_code == 401


def test_the_add_form_and_buttons(world, db):
    page = world["referee"][0].get("/clips/new").text
    assert "Dodaj klip bez meczu" in page and 'data-standalone="1"' in page and "II liga" in page
    for label in ("CC (pierwszy)", "cała obsada", "Konto sędziego", "Kategoria", "Opis"):
        assert label in page
    # a referee is preselected as the referee in the clip
    assert re.search(r'<option value="\d+" selected>Adam Sędzia', page)
    assert 'id="add-standalone"' in world["coach"][0].get("/clips").text
    assert "/clips/new" in world["coach"][0].get("/").text
    assert 'id="add-standalone"' not in world["plain"][0].get("/clips").text


# --- validation ------------------------------------------------------------------------------------------

@pytest.mark.parametrize("over,message", [
    ({"league": None}, "Wybierz ligę z listy"),
    ({"league": "Liga spoza listy"}, "Wybierz ligę z listy"),
    ({"function": None}, "Wskaż, kto gwiżdże"),
    ({"function": "U3"}, "Wskaż, kto gwiżdże"),
    ({"referee_name": None}, "Wybierz sędziego z listy kont albo wpisz"),
    ({"referee_user": "999"}, "nie jest aktywnym kontem sędziego"),
    ({"category_id": None}, "Wybierz kategorię"),
    ({"category_id": "99999"}, "Wybierz kategorię"),
    ({"description": "x" * 2001}, "Opis: najwyżej 2000"),
])
def test_required_fields_are_checked_before_any_byte_is_sent(world, db, over, message):
    r = start(world["coach"][0], db, **over)
    assert r.status_code == 422 and message in r.json()["detail"]
    assert db.scalar(select(UploadSession)) is None


def test_league_must_be_an_active_dictionary_entry(world, db):
    from app.models import League
    db.add(League(name="Stara liga", position=50, is_active=False))
    db.commit()
    assert start(world["coach"][0], db, league="Stara liga").status_code == 422


def test_custom_category_needs_its_name(world, db):
    custom = category_named(db, "własna")
    assert start(world["coach"][0], db, category_id=custom).status_code == 422
    assert start(world["coach"][0], db, category_id=custom, custom_category="Moja kategoria").status_code == 201


def test_account_or_typed_referee_and_crew(world, db):
    coach = world["coach"][0]
    ref = users(world)["referee"]
    assert start(coach, db, referee_name=None, referee_user=str(ref.id)).status_code == 201
    uploads.discard(db, db.scalar(select(UploadSession)))
    assert start(coach, db, function="crew", referee_name=None).status_code == 201  # no referee for the whole crew
    uploads.discard(db, db.scalar(select(UploadSession)))
    coach_user = users(world)["coach"]  # an account without the referee role cannot be picked
    assert start(coach, db, referee_name=None, referee_user=str(coach_user.id)).status_code == 422


# --- limits ----------------------------------------------------------------------------------------------

def test_size_limit_is_refused_at_the_start(world, db, monkeypatch):
    monkeypatch.setattr(config, "STANDALONE_MAX_BYTES", 2 * 1024 * 1024)
    r = start(world["coach"][0], db, size=3 * 1024 * 1024)
    assert r.status_code == 413 and "najwyżej 2 MB" in r.json()["detail"]
    assert db.scalar(select(UploadSession)) is None
    assert start(world["coach"][0], db, size=2 * 1024 * 1024).status_code == 201


def test_default_limits_are_500_mb_and_5_minutes():
    assert config.STANDALONE_MAX_BYTES == 500 * 1024 * 1024 and config.STANDALONE_MAX_SECONDS == 300
    assert standalone.duration_problem(300.4) is None
    assert "5:00" in standalone.duration_problem(301) and "7:12" in standalone.duration_problem(432)


@needs_ffmpeg
def test_too_long_file_is_rejected_after_probing_and_nothing_stays(world, db, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "STANDALONE_MAX_SECONDS", 3)
    data = _make_source(tmp_path / "long.mp4", seconds=6, brightness_steps=False).read_bytes()
    client = world["referee"][0]
    url = start(client, db, len(data)).headers["Location"]
    r = tus_patch(client, url, 0, data)
    assert r.status_code == 422 and "Klip jest za długi: trwa 0:06, a najdłuższy dozwolony to 0:03" in r.json()["detail"]
    assert "Przytnij plik" in r.json()["detail"]
    assert db.scalar(select(Match)) is None and db.scalar(select(Video)) is None and db.scalar(select(Job)) is None
    db.expire_all()
    assert db.scalar(select(UploadSession)) is None
    assert not list((config.DATA_DIR / "uploads").glob("*"))


@needs_ffmpeg
def test_a_file_that_is_not_a_video_is_rejected(world, db):
    client = world["referee"][0]
    url = start(client, db, 10).headers["Location"]
    r = tus_patch(client, url, 0, b"nie-wideo!")
    assert r.status_code == 422 and "Nie udało się odczytać tego pliku jako wideo" in r.json()["detail"]
    assert db.scalar(select(Match)) is None


@needs_ffmpeg
def test_worker_repeats_the_duration_check_when_ffprobe_was_missing_at_upload(world, db, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "STANDALONE_MAX_SECONDS", 3)
    data = _make_source(tmp_path / "long.mp4", seconds=6, brightness_steps=False).read_bytes()
    monkeypatch.setattr(uploads.vid, "ffmpeg_available", lambda: False)
    upload_clip(world["referee"][0], db, data)
    monkeypatch.undo()
    monkeypatch.setattr(config, "STANDALONE_MAX_SECONDS", 3)
    assert worker.run_once() is True
    db.expire_all()
    video = db.scalar(select(Video))
    assert video.status == "error" and "Klip jest za długi" in video.error


def test_disk_space_rules_apply_with_the_clip_size(world, db, disk_room):
    disk_room(1000)  # less than size + draft reserve + safety
    r = start(world["referee"][0], db, size=5000)
    assert r.status_code == 507
    rejection = db.scalar(select(UploadRejection))
    assert rejection.size_bytes == 5000 and rejection.filename == "klip.mp4"
    disk_room(100_000)
    assert start(world["referee"][0], db, size=5000).status_code == 201
    assert db.scalar(select(UploadSession)).reserved_bytes == 5000 + config.DRAFT_RESERVE_BYTES


def test_one_unfinished_upload_per_user_and_the_same_file_restarts(world, db):
    client = world["referee"][0]
    first = start(client, db, 1000, "a.mp4")
    assert first.status_code == 201
    other = start(client, db, 1000, "b.mp4")
    assert other.status_code == 409 and other.headers["X-Active-Upload"].startswith("/uploads/")
    again = start(client, db, 1000, "a.mp4")
    assert again.status_code == 201 and again.headers["Location"] != first.headers["Location"]
    assert db.query(UploadSession).count() == 1


def test_idle_upload_stops_reserving_space(world, db, disk_room):
    start(world["referee"][0], db, size=5000)
    up = db.scalar(select(UploadSession))
    assert uploads.reserved_bytes(db) == 5000 + config.DRAFT_RESERVE_BYTES
    up.updated_at = utcnow() - timedelta(minutes=120)
    db.commit()
    assert uploads.reserved_bytes(db) == 0


def test_another_user_cannot_touch_the_upload(world, db):
    url = start(world["referee"][0], db).headers["Location"]
    assert tus_patch(world["referee2"][0], url, 0, b"x").status_code == 404
    assert world["referee2"][0].get(url + "/clip").status_code == 404


def test_upload_start_is_audited(world, db):
    assert start(world["referee"][0], db).status_code == 201
    event = db.scalar(select(AuditEvent).where(AuditEvent.action == "upload.start"))
    assert event.label == "Rozpoczęcie wgrywania nagrania" and event.target == "clip bez meczu"


# --- the whole flow --------------------------------------------------------------------------------------

@needs_ffmpeg
def test_upload_conversion_and_clip_page(world, db, tmp_path):
    referee, ref_user = world["referee"]
    source = _make_source(tmp_path / "klip.mp4", seconds=4, brightness_steps=False)
    tag = make_tag(db, "DW")
    url = upload_clip(referee, db, source.read_bytes(), referee_name=None, referee_user=str(ref_user.id),
                      tags=str(tag.id))
    up = db.scalar(select(UploadSession))
    state = referee.get(url + "/clip").json()
    assert state["state"] == "converting" and state["percent"] == 0
    clip = db.scalar(select(Clip))
    assert clip.status == "queued" and clip.match.standalone and clip.author_id == ref_user.id
    assert clip.is_described and clip.described_by_id == ref_user.id and clip.category.name == "kroki"
    assert [t.code for t in clip.tags] == ["DW"] and clip.description.startswith("Trening")
    assert clip.official.function == "CC" and clip.official.user_id == ref_user.id and not clip.whole_team
    assert clip.match.level == "II liga" and clip.match.created_by == ref_user.id
    page = referee.get(f"/clips/{clip.id}").text
    assert "Trwa konwersja klipu" in page and "bez meczu" in page
    run_worker()
    db.expire_all()
    clip = db.get(Clip, clip.id)
    assert clip.status == "cut" and storage.exists(clip.clip_path) and clip.clip_version == 1
    video = clip.video
    assert video.status == "ready" and video.purged_at is not None and video.proxy_path is None
    assert video.original_path is None and not (config.DATA_DIR / "proxies" / f"{video.id}.mp4").exists()
    assert 3.5 < vid_duration(storage.local_path(clip.clip_path)) < 4.5
    state = referee.get(url + "/clip").json()
    assert state == {"state": "ready", "clip_id": clip.id, "clip_url": f"/clips/{clip.id}"}
    page = referee.get(f"/clips/{clip.id}").text
    assert "II liga" in page and 'id="clip-video"' in page and "Pobierz MP4" in page
    assert "II-liga_Sędzia_kroki_DW.mp4".replace("ę", "e") in page
    assert f"/matches/{clip.match_id}" not in page and "wszystkie klipy meczu" not in page
    assert "Poprzedni klip" not in page and "Kwarta" not in page
    assert "Adam Sędzia" in page and "/referees/" in page
    dl = referee.get(f"/clips/{clip.id}/download")
    assert dl.status_code == 200 and "II-liga_Sedzia_kroki_DW.mp4" in dl.headers["content-disposition"]
    assert db.get(UploadSession, up.id) is not None  # the session stays until cleanup, like for recordings


def vid_duration(path):
    from app import video as vid
    return vid.probe(path)["duration"]


def make_tag(db, code):
    from app.models import Tag
    tag = Tag(code=code, name=f"Tag {code}", position=10)
    db.add(tag)
    db.commit()
    return tag


def test_state_endpoint_reports_waiting_error_and_removal(world, db):
    client = world["referee"][0]
    url = start(client, db, 9).headers["Location"]
    assert client.get(url + "/clip").json() == {"state": "waiting"}
    clip = make_standalone_clip(db, users(world)["referee"], cut=False)
    up = db.scalar(select(UploadSession))
    up.metadata_json = '{"video_id": %d}' % clip.video_id
    db.commit()
    assert client.get(url + "/clip").json()["state"] == "converting"
    clip.video.status, clip.video.error = "error", "boom"
    db.commit()
    assert client.get(url + "/clip").json() == {"state": "error", "clip_id": clip.id, "clip_url": f"/clips/{clip.id}",
                                                "message": "boom"}
    uploads_clip = clip.id
    world["admin"][0].post(f"/clips/{uploads_clip}/delete")
    assert client.get(url + "/clip").status_code == 404


@needs_ffmpeg
def test_whole_crew_clip_flow(world, db, tmp_path):
    source = _make_source(tmp_path / "klip.mp4", seconds=2, brightness_steps=False)
    upload_clip(world["coach"][0], db, source.read_bytes(), function="crew", referee_name=None)
    clip = db.scalar(select(Clip))
    assert clip.whole_team and clip.official_id is None and clip.match.officials == []
    run_worker()
    page = world["coach"][0].get(f"/clips/{clip.id}").text
    assert "cała obsada" in page
    assert "II-liga_obsada_kroki.mp4" in world["coach"][0].get(f"/clips/{clip.id}/download").headers["content-disposition"]


# --- the carrier never shows as a match ------------------------------------------------------------------

def leaks(text, clip):
    return [token for token in ("Klip bez meczu · II liga", f"/matches/{clip.match_id}\"", f"/matches/{clip.match_id}?",
                                f"/videos/{clip.video_id}") if token in text]


def test_carrier_is_in_no_match_list_or_filter(world, db):
    ref = users(world)["referee"]
    real = make_match(db, created_by=ref)
    clip = make_standalone_clip(db, ref)
    admin = world["admin"][0]
    for url in ("/", "/?level=II+liga", f"/?person=u{ref.id}", "/?mine=1", "/?date_from=2000-01-01",
                "/clips?match_id=" + str(real.id)):
        page = admin.get(url).text
        assert f'href="/matches/{clip.match_id}"' not in page, url
    index = admin.get("/").text
    assert f'href="/matches/{real.id}"' in index and index.count('href="/matches/') >= 1
    from app import match_list
    result = match_list.list_matches(db, match_list.parse_filters({}), ref.id)
    assert result.total == 1 and [r.match.id for r in result.rows] == [real.id]
    assert match_list.list_matches(db, match_list.parse_filters({"mine": "1"}), ref.id).total == 1
    clips_page = admin.get("/clips").text
    select_html = clips_page.split('name="match_id"', 1)[1].split("</select>", 1)[0]
    assert str(real.id) in select_html and "bez meczu" not in select_html and f'value="{clip.match_id}"' not in select_html


def test_carrier_and_its_video_have_no_pages(world, db):
    ref = users(world)["referee"]
    clip = make_standalone_clip(db, ref)
    mid, vid_id = clip.match_id, clip.video_id
    for client in (world["admin"][0], world["referee"][0]):
        for url in (f"/matches/{mid}", f"/matches/{mid}/edit", f"/matches/{mid}/delete", f"/matches/{mid}/describe",
                    f"/matches/{mid}/videos-panel", f"/videos/{vid_id}", f"/videos/{vid_id}/edit",
                    f"/videos/{vid_id}/download", f"/videos/{vid_id}/stream", f"/api/videos/{vid_id}/state"):
            assert client.get(url).status_code == 404, url
        for url in (f"/matches/{mid}", f"/matches/{mid}/delete", f"/matches/{mid}/comments",
                    f"/matches/{mid}/self-assessments", f"/matches/{mid}/sheets", f"/matches/{mid}/scoresheets",
                    f"/videos/{vid_id}/delete", f"/videos/{vid_id}/update", f"/videos/{vid_id}/retry",
                    f"/share-links/videos/{vid_id}", f"/api/videos/{vid_id}/marks", f"/api/videos/{vid_id}/markers",
                    f"/api/videos/{vid_id}/quick-clip", f"/api/videos/{vid_id}/watch"):
            assert client.post(url, data={"body": "x"}, json=None).status_code == 404, url
    assert db.get(Match, mid) is not None


@pytest.mark.filterwarnings("ignore:Duplicate Operation ID")
def test_every_route_with_a_match_or_video_id_refuses_the_carrier(world, db):
    """A route that takes a match or recording id must not answer for the carrier (404), whatever the method."""
    from app.main import app
    clip = make_standalone_clip(db, users(world)["referee"])
    admin = world["admin"][0]
    checked = 0
    for path, methods in app.openapi()["paths"].items():
        if not ("{match_id}" in path or "{video_id}" in path) or path.startswith("/admin"):
            continue
        for method in methods:
            url = path.replace("{match_id}", str(clip.match_id)).replace("{video_id}", str(clip.video_id))
            url = re.sub(r"\{\w+\}", "1", url)
            r = admin.request(method.upper(), url, data={"body": "x"})
            assert r.status_code == 404, (method, path, r.status_code)
            checked += 1
    assert checked > 20


def test_admin_screens_do_not_present_the_carrier_as_a_match(world, db):
    ref = users(world)["referee"]
    clip = make_standalone_clip(db, ref, cut=False)
    clip.video.expires_at = utcnow()
    db.commit()
    admin = world["admin"][0]
    page = admin.get("/admin/retention").text
    assert "Klip bez meczu · II liga" in page and f'/matches/{clip.match_id}"' not in page
    leagues_page = admin.get("/admin/leagues").text
    assert "Klipy bez meczu" in leagues_page
    r = admin.post("/admin/leagues/1/delete")
    assert r.status_code == 409 and "klipach bez meczu (1)" in r.text
    assert admin.get("/admin/activity").status_code == 200


def test_activity_panel_names_pending_uploads_and_jobs_without_a_match_link(world, db):
    from app import activity
    ref = users(world)["referee"]
    start(world["referee"][0], db)
    make_standalone_clip(db, ref, cut=False)
    snapshot = activity.snapshot(db)
    row = snapshot["upload_rows"][0]
    assert row.match_id is None and row.match_title == "klip bez meczu"
    assert all(j.match_id is None and j.match_title == "Klip bez meczu · II liga" for j in snapshot["waiting_jobs"])
    page = world["admin"][0].get("/admin/activity").text
    assert "klip bez meczu" in page and "/matches/" not in re.sub(r'href="/matches/new"', "", page)


def test_notifications_and_digest_do_not_announce_a_match(world, db, mailbox):
    coach, coach_user = world["coach"]
    referee, ref_user = world["referee"]
    group = groups.create_group(db, coach_user, "Grupa", "")
    group.members.append(GroupMember(user_id=ref_user.id, role="referee"))
    db.commit()
    clip = make_standalone_clip(db, users(world)["referee2"], referee=ref_user)
    clip.described_at = utcnow()
    db.commit()
    assert coach.post(f"/clips/{clip.id}/rating", data={"verdict": "incorrect", "comment": "x"},
                      follow_redirects=False).status_code == 303
    note = db.scalar(select(Notification).where(Notification.recipient_id == ref_user.id))
    assert note.kind == "rating" and note.clip_id == clip.id
    page = referee.get("/notifications").text
    assert "w klipie bez meczu" in page and "w meczu" not in page
    since, until = utcnow().replace(year=utcnow().year - 1), utcnow().replace(year=utcnow().year + 1)
    result = digest.collect(db, coach_user, None, since, until, "https://klipy.example.pl")
    titles = [s.title for s in result.sections]
    assert titles == ["Klip bez meczu · II liga"], titles
    text = " ".join(e.text for s in result.sections for e in s.entries)
    assert "Nowy mecz" not in text and "nowy klip" in text
    assert all(s.url == f"https://klipy.example.pl/clips/{clip.id}" for s in result.sections)
    assert "bez meczu" in (digest.build_message(coach_user, result, "https://klipy.example.pl", "t").get_body().get_content())


def test_new_match_digest_event_skips_the_carrier(world, db):
    coach, coach_user = world["coach"]
    ref_user = users(world)["referee"]
    group = groups.create_group(db, coach_user, "Grupa", "")
    group.members.append(GroupMember(user_id=ref_user.id, role="referee"))
    db.commit()
    make_standalone_clip(db, users(world)["coach2"], referee=ref_user)
    since, until = utcnow().replace(year=utcnow().year - 1), utcnow().replace(year=utcnow().year + 1)
    pref = digest.get_pref(db, coach_user.id)
    pref.new_match_in_groups = True
    result = digest.collect(db, coach_user, pref, since, until, "https://x.pl")
    assert not any("Nowy mecz" in e.text for s in result.sections for e in s.entries)


def test_group_activity_does_not_count_the_carrier_as_a_recording(world, db):
    coach_user, ref_user = users(world)["coach"], users(world)["referee"]
    group = groups.create_group(db, coach_user, "Grupa", "")
    group.members.append(GroupMember(user_id=ref_user.id, role="referee"))
    db.commit()
    clip = make_standalone_clip(db, ref_user)
    row = groups.activity(db, group, 14)[0]
    assert row.recordings == 0 and row.markers == 1 and row.described == 1
    assert [c.id for c in groups.review_queue(db, group, coach_user.id)[0]] == [clip.id]


def test_referee_profile_shows_the_clip_but_not_a_fake_match(world, db):
    referee, ref_user = world["referee"]
    real = make_match(db, officials=(("CC", ref_user), ("U1", "Ktoś")), created_by=ref_user)
    make_ready_video(db, real)
    clip = make_standalone_clip(db, users(world)["coach"], referee=ref_user, description="Szkolenie")
    page = world["coach"][0].get(f"/referees/{ref_user.id}?period=all").text
    assert f'href="/clips/{clip.id}' in page and "bez meczu" in page
    assert f'href="/matches/{clip.match_id}"' not in page
    assert f'href="/matches/{real.id}"' in page
    assert re.search(r"Mecze: <strong>1</strong>", page)
    from app import referee_profile
    profile = referee_profile.build(db, ref_user, ref_user, "all", 1)
    assert profile.match_count == 1 and [r.match.id for r in profile.matches] == [real.id]
    assert profile.total.clips == 1 and [c.id for c in profile.clips] == [clip.id]


def test_typed_name_equal_to_an_account_name_counts_for_that_account(world, db):
    ref_user = users(world)["referee"]
    clip = make_standalone_clip(db, users(world)["coach"], referee="Adam Sędzia")
    assert world["admin"][0].get(f"/clips?person=u{ref_user.id}").text.count(f"/clips/{clip.id}") >= 1


def test_search_people_and_filters_offer_the_typed_referee(world, db):
    make_standalone_clip(db, users(world)["coach"], referee="Zofia Wpisana")
    page = world["admin"][0].get("/clips").text
    assert "Zofia Wpisana" in page


# --- the clip list ---------------------------------------------------------------------------------------

def test_list_marker_source_filter_and_paging(world, db, monkeypatch):
    ref = users(world)["referee"]
    match = make_match(db, created_by=ref)
    video = make_ready_video(db, match)
    own = Clip(match_id=match.id, video_id=video.id, author_id=ref.id, time_sec=30)
    db.add(own)
    db.commit()
    alone = make_standalone_clip(db, ref, league="II liga", description="bez meczu opis")
    admin = world["admin"][0]
    page = admin.get("/clips").text
    assert f'href="/clips/{own.id}' in page and f'href="/clips/{alone.id}' in page
    assert 'class="chip" title="Klip dodany bez meczu">bez meczu' in page and 'name="source"' in page
    only = admin.get("/clips?source=standalone").text
    assert f'href="/clips/{alone.id}' in only and f'href="/clips/{own.id}' not in only
    from_matches = admin.get("/clips?source=match").text
    assert f'href="/clips/{own.id}' in from_matches and f'href="/clips/{alone.id}' not in from_matches
    assert 'value="standalone" selected' in only
    assert f'href="/clips/{alone.id}' in admin.get("/clips?source=bzdura").text
    # other filters combine with the source and keep paging
    assert f'href="/clips/{alone.id}' in admin.get(f"/clips?source=standalone&category_id={alone.category_id}").text
    assert f'href="/clips/{alone.id}' not in admin.get("/clips?source=standalone&described=0").text
    monkeypatch.setattr(config, "CLIP_PAGE_SIZE", 1)
    first = admin.get("/clips").text
    assert "source=" not in first and "page=2" in first
    paged = admin.get("/clips?source=standalone&page=1").text
    assert f'href="/clips/{alone.id}' in paged
    assert "source=standalone" in admin.get("/clips?source=standalone&page=1").text


def test_period_filters_leave_out_clips_without_a_match(world, db):
    ref = users(world)["referee"]
    alone = make_standalone_clip(db, ref)
    admin = world["admin"][0]
    for query in ("period=none", "period=Q1"):
        assert f'href="/clips/{alone.id}' not in admin.get(f"/clips?{query}").text
    from app import clip_list
    assert clip_list.parse_filters({"source": "standalone", "page": "2"}).query(page=2) == "source=standalone&page=2"
    assert clip_list.parse_filters({"source": "standalone"}).active


def test_since_filter_uses_the_day_the_clip_was_added(world, db):
    from datetime import date, timedelta
    ref = users(world)["referee"]
    alone = make_standalone_clip(db, ref)
    admin = world["admin"][0]
    assert f'href="/clips/{alone.id}' in admin.get(f"/clips?since={date.today() - timedelta(days=1)}").text
    assert f'href="/clips/{alone.id}' not in admin.get(f"/clips?since={date.today() + timedelta(days=2)}").text


# --- ratings, comments, sets, sharing, downloads ---------------------------------------------------------

def test_rating_and_commenting_work_like_for_any_clip(world, db):
    ref_user = users(world)["referee"]
    clip = make_standalone_clip(db, users(world)["coach"], referee=ref_user)
    coach, referee, admin = world["coach"][0], world["referee"][0], world["admin"][0]
    assert coach.post(f"/clips/{clip.id}/rating", data={"verdict": "correct", "comment": "Dobra decyzja"},
                      follow_redirects=False).status_code == 303
    assert referee.post(f"/clips/{clip.id}/rating", data={"verdict": "correct"}).status_code == 403
    assert admin.post(f"/clips/{clip.id}/rating", data={"verdict": "correct"}).status_code == 403
    r = referee.post(f"/clips/{clip.id}/comments", data={"body": "Dziękuję za uwagę"}, follow_redirects=False)
    assert r.status_code == 303
    page = coach.get(f"/clips/{clip.id}").text
    assert "Dobra decyzja" in page and "Dziękuję za uwagę" in page
    assert "prawidłowa" in admin.get("/clips?source=standalone").text
    kinds = {n.kind: n.recipient_id for n in db.scalars(select(Notification))}
    assert kinds["rating"] == ref_user.id
    assert kinds["clip_comment"] == users(world)["coach"].id


def test_sets_share_links_and_downloads(world, db):
    from app.models import ShareLink, TrainingSet
    ref = users(world)["referee"]
    clip = make_standalone_clip(db, ref, tag_ids=[make_tag(db, "HD").id])
    coach, referee = world["coach"][0], world["referee"][0]
    r = coach.post(f"/clips/{clip.id}/sets", data={"set_id": "", "new_name": "Szkolenie"}, follow_redirects=False)
    assert r.status_code == 303
    training_set = db.scalar(select(TrainingSet))
    detail = coach.get(f"/sets/{training_set.id}").text
    assert "Klip bez meczu · II liga" in detail and f"/matches/{clip.match_id}" not in detail
    assert coach.get(f"/sets/{training_set.id}/clips/{clip.id}").status_code == 200
    dl = coach.get(f"/sets/{training_set.id}/clips/{clip.id}/download")
    assert dl.status_code == 200 and "II-liga_CC_kroki_HD.mp4" in dl.headers["content-disposition"]
    assert referee.post(f"/clips/{clip.id}/sets", data={"set_id": str(training_set.id)}).status_code == 403
    r = referee.post("/share-links", data={"clip_ids": [clip.id], "days": "7"}, follow_redirects=False)
    assert r.status_code == 303
    assert world["coach2"][0].post("/share-links", data={"clip_ids": [clip.id], "days": "7"},
                                   follow_redirects=False).status_code == 303
    assert world["referee2"][0].post("/share-links", data={"clip_ids": [clip.id], "days": "7"}).status_code == 403
    link = db.scalars(select(ShareLink)).first()
    code = referee.cookies.get("refclips_share", path="/share-links").split(".", 1)[1]
    public = referee.__class__(referee.app).get(f"/s/{code}")
    assert public.status_code == 200 and "II liga" in public.text and "Adam" not in public.text
    plain = referee.get(f"/clips/{clip.id}/download").headers["content-disposition"]
    assert "II-liga_Sedzia_kroki_HD.mp4" in plain
    assert link.items[0].clip_id == clip.id


def test_public_page_and_file_name_show_no_referee(world, db):
    ref = users(world)["referee"]
    clip = make_standalone_clip(db, ref)
    from app import services
    assert services.clip_filename(clip, with_referee=False) == "II-liga_kroki.mp4"
    assert services.clip_filename(clip) == "II-liga_Sedzia_kroki.mp4"
    assert clip.official_label == "CC · Adam Sędzia"


# --- editing and deleting --------------------------------------------------------------------------------

def update(client, clip, **fields):
    data = {"league": "II liga", "function": "CC", "referee_user": "", "referee_name": "Jan Kowalski",
            "category_id": str(clip.category_id), "custom_category": "", "description": "Nowy opis",
            "tags_form": "1"}
    data.update(fields)
    return client.post(f"/clips/{clip.id}/update", data=data, follow_redirects=False)


@pytest.mark.parametrize("who,edits,deletes", [
    ("admin", True, True), ("coach", True, False), ("coach2", True, False), ("referee", True, True),
    ("referee2", False, False), ("plain", False, False)])
def test_edit_and_delete_matrix(world, db, who, edits, deletes):
    """The clip was added by the referee `referee` (author) for the account `referee2`... except the rows
    below: `referee2` is the referee in the clip and may describe it, but not change its header or delete it.
    """
    clip = make_standalone_clip(db, users(world)["referee"], referee=users(world)["referee2"])
    client = world[who][0]
    describes = edits or who == "referee2"
    r = update(client, clip, league="II liga", referee_user=str(users(world)["referee2"].id), referee_name="")
    assert (r.status_code == 303) is describes, r.status_code
    if who == "plain":
        assert r.status_code == 403
    clip_id = clip.id
    assert (client.post(f"/clips/{clip_id}/delete", follow_redirects=False).status_code == 303) is deletes
    db.expire_all()
    assert (db.get(Clip, clip_id) is None) is deletes


def test_header_can_be_changed_only_by_staff_and_the_author(world, db):
    from app.models import League
    db.add(League(name="I liga", position=5))
    db.commit()
    clip = make_standalone_clip(db, users(world)["referee"], referee=users(world)["referee2"])
    slot_id = clip.official_id
    r = update(world["referee2"][0], clip, league="I liga", function="U1", referee_user="", referee_name="Kto Inny",
               description="Zmieniony tylko opis")
    assert r.status_code == 303
    db.expire_all()
    clip = db.get(Clip, clip.id)
    assert clip.description == "Zmieniony tylko opis" and clip.match.level == "II liga"
    assert clip.official.function == "CC" and clip.official.user_id == users(world)["referee2"].id
    assert update(world["coach"][0], clip, league="I liga", function="U1", referee_user="",
                  referee_name="Kto Inny").status_code == 303
    db.expire_all()
    clip = db.get(Clip, clip.id)
    assert clip.match.level == "I liga" and clip.official.function == "U1" and clip.official.name == "Kto Inny"
    assert clip.official_id == slot_id and clip.official.user_id is None and not clip.whole_team
    assert update(world["coach"][0], clip, function="crew").status_code == 303
    db.expire_all()
    clip = db.get(Clip, clip.id)
    assert clip.whole_team and clip.official_id is None and clip.match.officials == []
    assert "cała obsada" in world["coach"][0].get(f"/clips/{clip.id}").text
    assert update(world["coach"][0], clip, function="U2", referee_user=str(users(world)["referee"].id),
                  referee_name="").status_code == 303
    db.expire_all()
    clip = db.get(Clip, clip.id)
    assert not clip.whole_team and clip.official.function == "U2" and clip.official.user_id == users(world)["referee"].id


def test_edit_validates_like_the_add_form(world, db):
    clip = make_standalone_clip(db, users(world)["referee"])
    coach = world["coach"][0]
    for fields, message in (({"league": "Nie ma"}, "Wybierz ligę z listy"), ({"function": ""}, "Wskaż, kto gwiżdże"),
                            ({"referee_name": ""}, "Wybierz sędziego z listy kont"),
                            ({"category_id": ""}, "Wybierz kategorię")):
        r = update(coach, clip, **fields)
        assert r.status_code == 422 and message in r.text, (fields, r.status_code)
    assert db.get(Clip, clip.id).description == ""


def test_editing_the_current_inactive_league_is_allowed(world, db):
    from app.models import League
    clip = make_standalone_clip(db, users(world)["referee"])
    db.scalar(select(League).where(League.name == "II liga")).is_active = False
    db.commit()
    assert update(world["coach"][0], clip).status_code == 303


def test_tag_rules_are_those_of_normal_clips(world, db):
    tag = make_tag(db, "DW")
    clip = make_standalone_clip(db, users(world)["referee"], referee=users(world)["referee2"])
    r = update(world["referee2"][0], clip, tag_ids=[str(tag.id)], referee_user=str(users(world)["referee2"].id),
               referee_name="")
    db.expire_all()
    assert r.status_code == 303 and db.get(Clip, clip.id).tags == []  # in the clip, but not its author
    assert update(world["referee"][0], clip, tag_ids=[str(tag.id)]).status_code == 303
    db.expire_all()
    assert [t.code for t in db.get(Clip, clip.id).tags] == ["DW"]
    assert update(world["coach2"][0], clip).status_code == 303
    db.expire_all()
    assert db.get(Clip, clip.id).tags == []


def test_clip_page_edit_form_has_header_fields_only_for_those_who_may_edit_them(world, db):
    clip = make_standalone_clip(db, users(world)["referee"], referee=users(world)["referee2"])
    assert 'name="league"' in world["coach"][0].get(f"/clips/{clip.id}").text
    assert 'name="league"' in world["referee"][0].get(f"/clips/{clip.id}").text
    theirs = world["referee2"][0].get(f"/clips/{clip.id}").text
    assert 'name="league"' not in theirs and 'id="clip-form"' in theirs
    other = world["referee"][0].get(f"/clips/{clip.id}").text
    assert 'id="sc-function"' in other and 'name="official"' not in other
    assert 'id="clip-form"' not in world["plain"][0].get(f"/clips/{clip.id}").text


def test_deleting_removes_the_carrier_and_all_files(world, db):
    ref = users(world)["referee"]
    clip = make_standalone_clip(db, ref)
    keep = make_standalone_clip(db, ref)
    key, carrier, video_id, clip_id, keep_id, keep_key = (
        clip.clip_path, clip.match_id, clip.video_id, clip.id, keep.id, keep.clip_path)
    r = world["referee"][0].post(f"/clips/{clip_id}/delete", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/clips"
    db.expire_all()
    assert db.get(Match, carrier) is None and db.get(Video, video_id) is None and db.get(Clip, clip_id) is None
    assert not storage.exists(key) and storage.exists(keep_key)
    assert db.get(Clip, keep_id) is not None


def test_player_api_cannot_delete_a_clip_without_a_match(world, db):
    clip = make_standalone_clip(db, users(world)["referee"])
    assert world["admin"][0].delete(f"/api/clips/{clip.id}?confirm=true").status_code == 403
    assert db.get(Clip, clip.id) is not None


# --- retention -------------------------------------------------------------------------------------------

def test_full_recording_retention_never_removes_the_clip_file(world, db):
    ref = users(world)["referee"]
    clip = make_standalone_clip(db, ref)
    with storage.open_write(f"proxies/{clip.video_id}.mp4") as fh:
        fh.write(b"proxy")
    clip.video.proxy_path = f"proxies/{clip.video_id}.mp4"
    clip.video.expires_at = utcnow().replace(year=utcnow().year - 1)
    db.commit()
    result = retention.run_retention(db)
    assert result.purged == [clip.video_id]
    db.expire_all()
    clip = db.get(Clip, clip.id)
    assert clip.video.purged_at is not None and storage.exists(clip.clip_path) and clip.status == "cut"
    assert not storage.exists(f"proxies/{clip.video_id}.mp4")
    retention.cleanup_orphan_clips(db, min_age_seconds=0)
    retention.cleanup_orphan_videos(db, min_age_seconds=0)
    assert storage.exists(clip.clip_path)
    page = world["referee"][0].get(f"/clips/{clip.id}").text
    assert 'id="clip-video"' in page and "usunięte" not in page.lower()


def test_cut_places_the_converted_file_and_removes_the_recording(world, db):
    """What the worker does after the conversion, with a plain file standing in for the proxy."""
    ref = users(world)["referee"]
    clip = make_standalone_clip(db, ref, cut=False)
    video = clip.video
    with storage.open_write(f"proxies/{video.id}.mp4") as fh:
        fh.write(b"converted")
    video.proxy_path = f"proxies/{video.id}.mp4"
    db.commit()
    job = db.scalar(select(Job).where(Job.clip_id == clip.id, Job.type == "cut"))
    assert worker.claim_next(db).id == job.id
    worker.process_job(db, job)
    db.expire_all()
    clip = db.get(Clip, clip.id)
    assert clip.status == "cut" and clip.clip_version == 1 and storage.local_path(clip.clip_path).read_bytes() == b"converted"
    assert clip.video.purged_at is not None and clip.video.proxy_path is None
    assert not storage.exists(f"proxies/{video.id}.mp4")
    assert db.scalar(select(Job).where(Job.id == job.id)).status == "done"


def test_a_failed_cut_keeps_the_recording_for_a_retry(world, db):
    clip = make_standalone_clip(db, users(world)["referee"], cut=False)
    job = db.scalar(select(Job).where(Job.clip_id == clip.id, Job.type == "cut"))
    worker.claim_next(db)
    worker.process_job(db, job)  # no proxy file: the cut fails
    db.expire_all()
    clip = db.get(Clip, clip.id)
    assert clip.status == "error" and clip.video.purged_at is None
    page = world["referee"][0].get(f"/clips/{clip.id}").text
    assert 'id="cut-problem"' in page


# --- the carrier is flagged in the schema ----------------------------------------------------------------

def test_real_matches_are_never_flagged(db, world):
    match = make_match(db)
    assert match.standalone is False
    clip = make_standalone_clip(db, users(world)["referee"])
    assert clip.match.standalone is True and clip.match.title == "Klip bez meczu · II liga"
    assert clip.match.teams == "klip bez meczu"
    assert db.scalars(select(Match.id).where(standalone.real_matches())).all() == [match.id]
