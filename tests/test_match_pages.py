from datetime import datetime

import pytest

from app import config, leagues
from app.models import Clip, League, Match, PeriodMark, User, Video
from tests.helpers import make_league, make_match, make_ready_video, make_user

JSON = {"Accept": "application/json"}
API = "/api/frontend"
BASE = {"date": "2026-10-28", "level": "II liga", "team_a_name": "Legia", "team_a_color": "białe",
        "team_b_name": "Wisła", "team_b_color": "ciemne"}


def test_match_detail_header(make_client, db):
    client, me = make_client("coach", name="Trener Tomasz")
    ref = make_user(db, ["referee"], email="r@example.com", name="Rafał Sędzia")
    match = make_match(db, officials=(("CC", ref), ("U1", "Ewa Druga"), ("U2", me)), created_by=me)
    match.team_a_color, match.team_b_color = "czerwone", "granatowe"
    db.commit()
    data = client.get(f"{API}/matches/{match.id}").json()
    assert data["date"] == "2026-10-28" and data["level"] == "II liga"
    assert data["teams_detail"] == [{"name": "Legia", "color": "czerwone", "hex": "#d32f2f"},
                                    {"name": "Wisła", "color": "granatowe", "hex": "#1a2a5a"}]
    assert data["created_by"] == "Trener Tomasz" and data["created_on"]
    assert [(o["function"], o["name"], o["user_id"]) for o in data["officials"]] == [
        ("CC", "Rafał Sędzia", ref.id), ("U1", "Ewa Druga", None), ("U2", "Trener Tomasz", me.id)]
    assert data["me"] == me.id
    assert sum(1 for o in data["officials"] if o["user_id"] is not None) == 2
    assert data["videos"] == [] and data["clips"]["items"] == []


def test_match_detail_edit_and_delete_flags_depend_on_permissions(make_client, db):
    owner_client, owner = make_client("coach")
    other_client, _ = make_client("coach")
    admin_client, _ = make_client("admin")
    match = make_match(db, created_by=owner)
    for client, visible in ((owner_client, True), (admin_client, True), (other_client, False)):
        data = client.get(f"{API}/matches/{match.id}").json()
        assert data["can_edit"] is visible and data["can_delete"] is visible
        assert (client.get(f"/matches/{match.id}/edit", headers=JSON).status_code == 200) is visible


def test_match_detail_lists_clips_with_period_and_undescribed_mark(client, db):
    ref = make_user(db, ["referee"], email="r@example.com", name="Rafał Sędzia")
    match = make_match(db, officials=(("CC", ref), ("U1", "Ewa Druga")))
    video = make_ready_video(db, match)
    db.add_all([PeriodMark(video_id=video.id, period="Q1", time_sec=60),
                PeriodMark(video_id=video.id, period="Q2", time_sec=660)])
    done = Clip(match_id=match.id, video_id=video.id, time_sec=660 + 252, official_id=match.official("CC").id,
                described_at=datetime(2026, 10, 29), status="cut")
    pending = Clip(match_id=match.id, video_id=video.id, time_sec=100, official_id=match.official("U1").id)
    team = Clip(match_id=match.id, video_id=video.id, time_sec=30, whole_team=True, described_at=datetime(2026, 10, 29))
    db.add_all([done, pending, team])
    db.commit()
    clips = client.get(f"{API}/matches/{match.id}").json()["clips"]
    assert clips["all_total"] == 3 and clips["undescribed"] == 1
    assert {c["id"]: c["described"] for c in clips["items"]} == {done.id: True, pending.id: False, team.id: True}
    library = {c["id"]: c for c in client.get(f"{API}/clips?match_id={match.id}").json()["items"]}
    assert library[done.id]["period"].startswith("Q2 · 4:12 ")
    assert library[pending.id]["period"].startswith("Q1 · 0:40 ")
    assert library[team.id]["period"].startswith("kwarta nieustalona")
    assert "Rafał Sędzia" in library[done.id]["official"] and library[team.id]["official"] == "cały zespół"
    assert "Ewa Druga" in library[pending.id]["official"]


def test_match_detail_without_clips(client, db):
    match = make_match(db)
    clips = client.get(f"{API}/matches/{match.id}").json()["clips"]
    assert clips["items"] == [] and clips["total"] == 0 and clips["all_total"] == 0 and clips["undescribed"] == 0


def test_match_detail_shows_state(client, db):
    match = make_match(db)
    assert client.get(f"{API}/matches/{match.id}").json()["state"]["code"] == "none"
    make_ready_video(db, match)
    assert client.get(f"{API}/matches/{match.id}").json()["state"]["code"] == "no_marks"


def delete_counts_setup(db):
    match = make_match(db)
    v1, v2 = make_ready_video(db, match), make_ready_video(db, match)
    db.add_all([Clip(match_id=match.id, video_id=v1.id, time_sec=1, described_at=datetime(2026, 10, 29)),
                Clip(match_id=match.id, video_id=v1.id, time_sec=2),
                Clip(match_id=match.id, video_id=v2.id, time_sec=3)])
    db.commit()
    return match


def test_match_detail_counts_what_a_delete_would_remove(client, db):
    match = delete_counts_setup(db)
    data = client.get(f"{API}/matches/{match.id}").json()
    assert len(data["videos"]) == 2
    assert data["clips"]["all_total"] == 3 and data["clips"]["undescribed"] == 2


def test_delete_removes_the_match_with_its_recordings_and_clips(client, db):
    match = delete_counts_setup(db)
    match_id = match.id
    r = client.post(f"/matches/{match_id}/delete", headers=JSON)
    assert r.status_code == 204
    db.expire_all()
    assert db.get(Match, match_id) is None and db.query(Clip).count() == 0 and db.query(Video).count() == 0


def test_delete_without_recordings(client, db):
    match = make_match(db)
    match_id = match.id
    assert client.post(f"/matches/{match_id}/delete", headers=JSON).status_code == 204
    db.expire_all()
    assert db.get(Match, match_id) is None


def test_delete_permissions(make_client, db):
    owner_client, owner = make_client("referee")
    other_client, _ = make_client("coach")
    member_client, member = make_client("referee")
    match = make_match(db, officials=(("CC", owner), ("U1", member)), created_by=owner)
    match_id = match.id
    assert other_client.post(f"/matches/{match_id}/delete", headers=JSON).status_code == 403
    assert member_client.post(f"/matches/{match_id}/delete", headers=JSON).status_code == 403
    assert owner_client.post("/matches/9999/delete", headers=JSON).status_code == 404
    db.expire_all()
    assert db.get(Match, match_id) is not None
    assert owner_client.post(f"/matches/{match_id}/delete", headers=JSON).status_code == 204
    db.expire_all()
    assert db.get(Match, match_id) is None


def test_level_choices_list_active_leagues_in_admin_order(client, db):
    make_league(db, "Ekstraklasa")
    make_league(db, "Stara liga", active=False)
    make_league(db, "Żaki")
    form = client.get("/matches/new", headers=JSON).json()
    assert form["levels"] == ["II liga", "Ekstraklasa", "Żaki"]
    assert form["extra_level"] is None and form["values"]["level"] == ""


def test_level_choices_without_leagues_tell_who_may_manage_them(client, make_client, db):
    db.query(League).delete()
    db.commit()
    form = client.get("/matches/new", headers=JSON).json()
    assert form["levels"] == [] and form["can_manage_leagues"] is True
    referee, _ = make_client("referee")
    form = referee.get("/matches/new", headers=JSON).json()
    assert form["levels"] == [] and form["can_manage_leagues"] is False


def test_edit_form_preselects_the_current_league(client, db):
    match = make_match(db)
    form = client.get(f"/matches/{match.id}/edit", headers=JSON).json()
    assert form["values"]["level"] == "II liga" and "II liga" in form["levels"] and form["extra_level"] is None


def test_edit_form_keeps_an_inactive_or_legacy_level_as_an_extra_option(client, db):
    make_league(db, "Stara liga", active=False)
    for stored in ("Stara liga", "ii LIGA", "Nieznana"):
        match = make_match(db)
        match.level = stored
        db.commit()
        form = client.get(f"/matches/{match.id}/edit", headers=JSON).json()
        assert form["values"]["level"] == stored and form["extra_level"] == stored, stored
        assert stored not in form["levels"]
        r = client.post(f"/matches/{match.id}", headers=JSON, data={
            **BASE, "level": stored, "team_a_name": "Nowa", "cc_name": "A B", "u1_name": "C D"})
        assert r.status_code == 200
        db.expire_all()
        assert db.get(Match, match.id).level == stored and db.get(Match, match.id).team_a_name == "Nowa"


def test_the_extra_option_is_not_offered_for_a_new_match_or_an_active_level(client, db):
    make_league(db, "Stara liga", active=False)
    form = client.get("/matches/new", headers=JSON).json()
    assert form["extra_level"] is None and "Stara liga" not in form["levels"]
    match = make_match(db)
    assert client.get(f"/matches/{match.id}/edit", headers=JSON).json()["extra_level"] is None


def test_match_with_an_unknown_level_is_rejected_on_create_and_edit(client, db):
    make_league(db, "Stara liga", active=False)
    data = {**BASE, "cc_name": "A B", "u1_name": "C D"}
    for level in ("Wymyślona", "ii liga", "Stara liga"):
        r = client.post("/matches", data={**data, "level": level}, headers=JSON)
        assert r.status_code == 422 and r.json()["detail"] == "Wybierz ligę z listy.", level
    assert db.query(Match).count() == 0
    match = make_match(db)
    r = client.post(f"/matches/{match.id}", data={**data, "level": "Wymyślona"}, headers=JSON)
    assert r.status_code == 422 and r.json()["detail"] == "Wybierz ligę z listy."
    r = client.post(f"/matches/{match.id}", data={**data, "level": "Stara liga"}, headers=JSON)
    assert r.status_code == 422
    db.expire_all()
    assert db.get(Match, match.id).level == "II liga"


def test_match_level_is_optional_and_a_new_active_league_is_accepted(client, db):
    make_league(db, "III liga")
    data = {**BASE, "cc_name": "A B", "u1_name": "C D"}
    r = client.post("/matches", data={**data, "level": "III liga"}, headers=JSON)
    assert r.status_code == 201 and db.query(Match).one().level == "III liga"
    r = client.post("/matches", data={**data, "level": ""}, headers=JSON)
    assert r.status_code == 201 and sorted(m.level for m in db.query(Match)) == ["", "III liga"]


def test_match_filter_levels_are_leagues_in_order_then_legacy_values(client, db):
    make_league(db, "Ekstraklasa")
    make_league(db, "Stara liga", active=False)
    for level in ("Juniorzy U18", " Żaki ", "II liga", "", "ii liga", "Juniorzy U18"):
        make_match(db).level = level
    db.commit()
    expected = ["II liga", "Ekstraklasa", "Stara liga", "ii liga", "Juniorzy U18", "Żaki"]
    assert leagues.filter_levels(db) == expected
    assert client.get(f"{API}/matches").json()["levels"] == expected


def test_match_form_validation_error_is_reported_and_nothing_is_saved(client, db):
    ref = make_user(db, ["referee"], email="r@example.com", name="Rafał Sędzia")
    make_league(db, "Liga testowa")
    data = {**BASE, "date": "", "level": "Liga testowa", "team_a_color": "zielone",
            "cc_user": str(ref.id), "u1_name": "Ewa Druga", "u2_name": "Kuba"}
    r = client.post("/matches", data=data, headers=JSON)
    assert r.status_code == 422 and r.json()["detail"] == "Podaj poprawną datę meczu."
    assert db.query(Match).count() == 0


def test_match_form_missing_position_and_too_long_field(client, db):
    r = client.post("/matches", data={**BASE, "cc_name": "Jan Pierwszy"}, headers=JSON)
    assert r.status_code == 422 and "brakuje pozycji U1" in r.json()["detail"]
    r = client.post("/matches", data={**BASE, "level": "x" * 101, "cc_name": "A B", "u1_name": "C D"}, headers=JSON)
    assert r.status_code == 422 and "Liga: najwyżej 100 znaków" in r.json()["detail"]
    assert db.query(Match).count() == 0


def test_edit_form_validation_error_keeps_old_data_in_db(client, db):
    match = make_match(db)
    make_league(db, "Nowa liga")
    r = client.post(f"/matches/{match.id}", headers=JSON, data={
        **BASE, "level": "Nowa liga", "date": "32.13.2026", "cc_name": "A B", "u1_name": "C D"})
    assert r.status_code == 422 and "Podaj poprawną datę" in r.json()["detail"]
    db.expire_all()
    stored = db.get(Match, match.id)
    assert stored.level == "II liga" and stored.date.isoformat() == "2026-10-28"


def test_referee_not_in_crew_cannot_save_a_match(make_client, db):
    client, ref = make_client("referee", name="Rafał Sędzia")
    make_league(db, "Liga testowa")
    data = {**BASE, "level": "Liga testowa", "cc_name": "Jan Pierwszy", "u1_name": "Ewa Druga"}
    r = client.post("/matches", data=data, headers=JSON)
    assert r.status_code == 403
    assert "Jako sędzia możesz zapisać tylko mecz, w którego obsadzie jesteś" in r.json()["detail"]
    assert db.query(Match).count() == 0


def test_referee_editing_own_match_cannot_drop_self(make_client, db):
    client, ref = make_client("referee", name="Rafał Sędzia")
    match = make_match(db, officials=(("CC", ref), ("U1", "Ewa Druga")), created_by=ref)
    r = client.post(f"/matches/{match.id}", data={**BASE, "cc_name": "Jan Pierwszy", "u1_name": "Ewa Druga"},
                    headers=JSON)
    assert r.status_code == 403 and "Jako sędzia możesz zapisać tylko mecz" in r.json()["detail"]
    db.expire_all()
    assert db.get(Match, match.id).official("CC").user_id == ref.id


def test_admin_new_account_with_a_taken_email_is_rejected(admin, db):
    make_user(db, ["coach"], email="zajety@example.com", name="Zajęty")
    r = admin[0].post("/admin/users", headers=JSON,
                      data={"name": "Nowy Użytkownik", "email": "ZAJETY@example.com", "roles": ["coach", "admin"]})
    assert r.status_code == 422 and r.json()["detail"] == "Konto z tym adresem e-mail już istnieje."
    assert db.query(User).filter(User.name == "Nowy Użytkownik").count() == 0


def test_admin_role_change_leaving_no_admin_is_rejected(admin, db):
    admin_user = admin[1]
    other = make_user(db, ["coach"], email="c@example.com", name="Cezary Trener")
    r = admin[0].post(f"/admin/users/{admin_user.id}/roles", data={"roles": ["coach"]}, headers=JSON)
    assert r.status_code == 422 and "co najmniej jeden aktywny administrator" in r.json()["detail"]
    db.expire_all()
    assert "admin" in db.get(User, admin_user.id).roles and other.roles == {"coach"}


@pytest.fixture()
def standalone_errors(monkeypatch):
    """The error page the app serves once the classic UI is gone."""
    monkeypatch.setattr(config, "CLASSIC_UI", False)


def test_error_page_for_missing_match_has_heading_and_message(client, standalone_errors):
    r = client.get("/matches/9999", headers={"Accept": "text/html"})
    assert r.status_code == 404
    assert "<h1>Nie znaleziono</h1>" in r.text and "Nie ma takiego meczu" in r.text
    assert 'href="/matches"' in r.text


def test_error_page_403_for_forbidden_navigation(make_client, db, standalone_errors):
    client, _ = make_client("referee")
    match = make_match(db, created_by=None)
    r = client.get(f"/matches/{match.id}/edit", headers={"Accept": "text/html"})
    assert r.status_code == 403 and "<h1>Brak dostępu</h1>" in r.text and "Brak uprawnień" in r.text


def test_unknown_page_and_bad_id_in_browser(client, standalone_errors):
    r = client.get("/no/such/page", headers={"Accept": "text/html"})
    assert r.status_code == 404 and "Nie ma takiej strony" in r.text and "Not Found" not in r.text
    r = client.get("/matches/abc", headers={"Accept": "text/html"})
    assert r.status_code == 422 and "<h1>Nieprawidłowe dane</h1>" in r.text


def test_api_errors_stay_json(client):
    r = client.get("/api/videos/abc/state")
    assert r.status_code == 422 and "detail" in r.json()
    assert client.get("/api/videos/9999/state").status_code == 404
