import re
from datetime import datetime

import pytest

from app import clip_list
from app.models import Clip
from tests.helpers import category_named, make_match, make_ready_video, make_user, mark_periods

JSON = {"Accept": "application/json"}
API = "/api/frontend"


@pytest.fixture()
def tab(db, client):
    ref = make_user(db, ["referee"], email="r@example.com", name="Rafał Sędzia")
    match = make_match(db, officials=(("CC", ref), ("U1", "Ewa Druga")))
    video = mark_periods(db, make_ready_video(db, match, duration=900), times=(0.0, 100.0, 200.0, 300.0))
    cc, u1 = match.official("CC"), match.official("U1")
    done = datetime(2026, 10, 29, 12, 0)

    def clip(t, **kw):
        c = Clip(match_id=match.id, video_id=video.id, time_sec=t, **kw)
        db.add(c)
        db.commit()
        return c

    clips = dict(
        q1_cc=clip(30, official_id=cc.id, category_id=category_named(db, "kroki"), described_at=done,
                   description="Przekroczył linię " + "bardzo " * 20 + "długo", status="cut"),
        q1_none=clip(60),
        q2_u1=clip(150, official_id=u1.id, category_id=category_named(db, "aut"), described_at=done),
        q2_team=clip(180, whole_team=True, category_id=category_named(db, "własna"), custom_category="Kontakt z ławką",
                     described_at=done),
        q4_cc=clip(350, official_id=cc.id, category_id=category_named(db, "aut")),
    )
    return dict(match=match, video=video, clips=clips, cc=cc, u1=u1, ref=ref)


def listed(data, clips):
    """Keys of the fixture clips in the order the tab lists them."""
    by_id = {c.id: k for k, c in clips.items()}
    return [by_id[item["id"]] for item in data["clips"]["items"] if item["id"] in by_id]


def tab_data(client, match, **params):
    return client.get(f"{API}/matches/{match.id}", params=params).json()


def library(client, **params):
    return client.get(f"{API}/clips", params=params).json()


def test_tab_lists_the_columns_of_every_clip(client, tab):
    data = tab_data(client, tab["match"])
    c = tab["clips"]
    clips = data["clips"]
    assert clips["all_total"] == 5 and clips["undescribed"] == 2 and clips["total"] == 5
    rows = {item["id"]: item for item in clips["items"]}
    assert rows[c["q1_cc"].id]["category"] == "kroki"
    assert rows[c["q1_cc"].id]["description"] == c["q1_cc"].description and rows[c["q1_cc"].id]["time"] == "0:30"
    assert rows[c["q2_team"].id]["category"] == "Kontakt z ławką"
    assert rows[c["q1_none"].id]["described"] is False and rows[c["q1_cc"].id]["described"] is True
    listing = {item["id"]: item for item in library(client, match_id=tab["match"].id)["items"]}
    assert listing[c["q1_cc"].id]["official"] == "CC · Rafał Sędzia"
    assert listing[c["q2_u1"].id]["official"] == "U1 · Ewa Druga"
    assert listing[c["q2_team"].id]["official"] == "cały zespół"
    assert listing[c["q1_none"].id]["official"] == ""
    assert listing[c["q1_none"].id]["period"].startswith("Q1 · 1:00 ")
    assert listing[c["q2_u1"].id]["period"].startswith("Q2 · 0:50 ")
    assert listing[c["q1_cc"].id]["period"].startswith("Q1 · 0:30 ")
    assert all(item["comments"] == 0 and item["ratings"] == 0 for item in listing.values())


def test_each_filter_alone(client, tab):
    m, c = tab["match"], tab["clips"]
    every = ["q1_cc", "q1_none", "q2_u1", "q2_team", "q4_cc"]
    assert listed(tab_data(client, m), c) == every
    assert listed(tab_data(client, m, person=clip_list_key(tab, "cc")), c) == ["q1_cc", "q4_cc"]
    assert listed(tab_data(client, m, person=clip_list_key(tab, "u1")), c) == ["q2_u1"]
    assert listed(tab_data(client, m, person="team"), c) == ["q2_team"]
    assert listed(tab_data(client, m, category_id=category_named_id(client, "aut")), c) == ["q2_u1", "q4_cc"]
    assert listed(tab_data(client, m, period="Q2"), c) == ["q2_u1", "q2_team"]
    assert listed(tab_data(client, m, period="Q4"), c) == ["q4_cc"]
    assert listed(tab_data(client, m, described="1"), c) == ["q1_cc", "q2_u1", "q2_team"]
    assert listed(tab_data(client, m, described="0"), c) == ["q1_none", "q4_cc"]


def test_filter_combinations_and_empty_result(client, tab):
    m, c = tab["match"], tab["clips"]
    cc = clip_list_key(tab, "cc")
    assert listed(tab_data(client, m, person=cc, described="0"), c) == ["q4_cc"]
    assert listed(tab_data(client, m, person=cc, period="Q1", described="1"), c) == ["q1_cc"]
    assert listed(tab_data(client, m, category_id=category_named_id(client, "aut"), period="Q2"), c) == ["q2_u1"]
    data = tab_data(client, m, person="team", period="Q1")
    assert listed(data, c) == [] and data["clips"]["total"] == 0
    assert data["clips"]["all_total"] == 5 and data["clips"]["undescribed"] == 2


def test_period_none_filter_finds_unresolved_quarter(client, tab, db):
    db.delete(tab["video"].marks[0])
    db.commit()
    data = tab_data(client, tab["match"], period="none")
    assert set(listed(data, tab["clips"])) == {"q1_cc", "q1_none"}


def test_invalid_filter_values_are_ignored(client, tab):
    data = tab_data(client, tab["match"], period="Q9", described="x", category_id="abc", person="")
    assert len(listed(data, tab["clips"])) == 5


def test_tab_echoes_the_applied_filters_and_offers_the_choices(client, tab):
    aut = category_named_id(client, "aut")
    clips = tab_data(client, tab["match"], period="Q2", described="1", category_id=aut)["clips"]
    assert clips["filters"] == {"person": "", "category_id": str(aut), "period": "Q2", "described": "1", "rating": ""}
    labels = [option["label"] for option in clips["options"]["person"]]
    assert labels == ["CC · Rafał Sędzia", "U1 · Ewa Druga", "Cały zespół"]
    assert {"Q1", "Q4", "none"} <= {option["value"] for option in clips["options"]["period"]}
    assert str(aut) in [option["value"] for option in clips["options"]["category_id"]]
    assert [option["value"] for option in clips["options"]["described"]] == ["1", "0"]


def test_global_list_uses_the_same_filters(client, tab, db):
    other = make_match(db)
    ov = make_ready_video(db, other)
    mark_periods(db, ov)
    stray = Clip(match_id=other.id, video_id=ov.id, time_sec=20, whole_team=True, described_at=datetime(2026, 10, 30))
    db.add(stray)
    db.commit()
    c = tab["clips"]

    def ids(**params):
        return [item["id"] for item in library(client, **params)["items"]]

    assert len(listed({"clips": library(client)}, c)) == 5 and stray.id in ids()
    assert listed({"clips": library(client, match_id=tab["match"].id, described="0")}, c) == ["q1_none", "q4_cc"]
    assert sorted(ids(person="team")) == sorted([c["q2_team"].id, stray.id])
    assert ids(period="Q4") == [c["q4_cc"].id]
    options = library(client)["options"]
    assert {"match_id", "person", "category_id", "period", "described"} <= set(options)


def test_tab_polls_while_a_clip_in_the_filtered_list_is_pending(client, tab, db):
    for clip in tab["clips"].values():
        clip.status = "cut"
    tab["clips"]["q4_cc"].status = "queued"
    db.commit()
    assert tab_data(client, tab["match"], described="0")["pending"] is True
    assert tab_data(client, tab["match"], described="1")["pending"] is False


def test_tab_polls_while_a_recording_is_converting(client, tab, db):
    for clip in tab["clips"].values():
        clip.status = "cut"
    db.commit()
    assert tab_data(client, tab["match"])["pending"] is False
    tab["video"].status = "processing"
    db.commit()
    assert tab_data(client, tab["match"])["pending"] is True


def clip_data(client, clip, **params):
    return client.get(f"{API}/clips/{clip.id}", params=params).json()


def test_previous_and_next_follow_recording_time(client, tab):
    c = tab["clips"]
    mid = clip_data(client, c["q2_u1"])
    assert mid["previous"] == {"id": c["q1_none"].id, "time": "1:00"}
    assert mid["next"] == {"id": c["q2_team"].id, "time": "3:00"}
    assert clip_data(client, c["q1_cc"])["previous"] is None
    assert clip_data(client, c["q4_cc"])["next"] is None


def test_previous_and_next_respect_the_filters_we_came_from(client, tab):
    c = tab["clips"]
    assert clip_data(client, c["q1_cc"], described="1")["next"]["id"] == c["q2_u1"].id  # skips the undescribed one
    data = clip_data(client, c["q2_team"], described="1", period="Q2")
    assert data["previous"]["id"] == c["q2_u1"].id and data["next"] is None
    # the current clip does not match the filter (e.g. it was just described): neighbours still follow
    # the filter
    data = clip_data(client, c["q1_none"], described="1")
    assert data["previous"]["id"] == c["q1_cc"].id and data["next"]["id"] == c["q2_u1"].id
    assert clip_data(client, c["q4_cc"], match_id="9999")["next"] is None


def test_clip_detail_shows_description_fields_and_empty_ratings(client, tab):
    data = clip_data(client, tab["clips"]["q2_team"])
    assert data["official"] == "cały zespół" and data["category"] == "Kontakt z ławką"
    assert data["period"] == "Q2 · 1:20 od początku kwarty (czas nagrania)"
    assert data["described"] is True and data["time"] == "3:00"
    assert data["match"] == {"id": tab["match"].id, "title": tab["match"].title}
    assert data["ratings"] == [] and data["comments"] == []


def test_full_recording_link_only_while_the_full_video_exists(client, tab, db):
    assert clip_data(client, tab["clips"]["q1_cc"])["recording"] == {"video_id": tab["video"].id, "t": 30.0}
    tab["video"].purged_at = datetime(2026, 11, 1)
    db.commit()
    assert clip_data(client, tab["clips"]["q1_cc"])["recording"] is None


def test_error_state_outside_the_recording_offers_only_delete(client, tab, db):
    clip = tab["clips"]["q4_cc"]
    clip.status, clip.error = "error", "Moment poza nagraniem: 99:00 (nagranie trwa 15:00)"
    db.commit()
    data = clip_data(client, clip)
    assert "Moment poza nagraniem" in data["cut_error"] and "więc klipu nie da się wyciąć" in data["cut_error"]
    assert data["can_recut"] is False and data["can_delete"] is True


def test_error_state_with_cut_failure_offers_recut_and_delete(client, tab, db):
    clip = tab["clips"]["q4_cc"]
    clip.status, clip.error = "error", "ffmpeg zakończył się błędem"
    db.commit()
    data = clip_data(client, clip)
    assert data["cut_error"] == "Nie udało się wyciąć klipu: ffmpeg zakończył się błędem"
    assert data["can_recut"] is True and data["can_delete"] is True
    assert client.post(f"/clips/{clip.id}/recut", headers=JSON).status_code == 204
    db.refresh(clip)
    assert clip.status == "queued" and clip.error is None


def test_recut_after_purge_is_refused_and_not_offered(client, tab, db):
    clip = tab["clips"]["q4_cc"]
    clip.status, clip.error = "error", "ffmpeg zakończył się błędem"
    tab["video"].purged_at = datetime(2026, 11, 1)
    db.commit()
    data = clip_data(client, clip)
    assert "nie ma już na serwerze" in data["cut_error"] and data["can_recut"] is False
    assert client.post(f"/clips/{clip.id}/recut", headers=JSON).status_code == 409
    db.refresh(clip)
    assert clip.status == "error"


def test_error_state_actions_hidden_from_viewers_without_rights(make_client, tab, db):
    clip = tab["clips"]["q4_cc"]
    clip.status, clip.error = "error", "ffmpeg zakończył się błędem"
    db.commit()
    outsider, _ = make_client("referee")
    data = clip_data(outsider, clip)
    assert "Nie udało się wyciąć klipu" in data["cut_error"]
    assert data["can_recut"] is False and data["can_delete"] is False and data["editor"] is None
    assert outsider.post(f"/clips/{clip.id}/recut", headers=JSON).status_code == 403
    assert outsider.post(f"/clips/{clip.id}/delete", headers=JSON).status_code == 403


def test_download_name_pattern_is_level_surname_category(tab, db):
    from app import services
    c = tab["clips"]
    assert services.clip_filename(c["q1_cc"]) == "II-liga_Sedzia_kroki.mp4"
    assert services.clip_filename(c["q2_u1"]) == "II-liga_Druga_aut.mp4"
    assert services.clip_filename(c["q2_team"]) == "II-liga_zespol_Kontakt-z-lawka.mp4"
    assert services.clip_filename(c["q1_none"]) == "II-liga.mp4"
    c["q4_cc"].category_id = None
    c["q4_cc"].custom_category = "Zażółć gęślą jaźń / <script>" + "x" * 90
    name = services.clip_filename(c["q4_cc"])
    assert re.fullmatch(r"II-liga_Sedzia_[A-Za-z0-9-]{1,40}\.mp4", name), name


def test_download_name_follows_description_changes(client, tab, db):
    from app.storage import storage
    clip = tab["clips"]["q2_u1"]
    clip.clip_path, clip.status = "clips/x.mp4", "cut"
    with storage.open_write(clip.clip_path) as fh:
        fh.write(b"mp4")
    db.commit()
    cd = client.get(f"/clips/{clip.id}/download").headers["content-disposition"]
    assert 'filename="II-liga_Druga_aut.mp4"' in cd
    r = client.post(f"/clips/{clip.id}/update", headers=JSON, data={
        "official": str(tab["cc"].id), "category_id": str(category_named(db, "techniczny"))})
    assert r.status_code == 204
    cd = client.get(f"/clips/{clip.id}/download").headers["content-disposition"]
    assert 'filename="II-liga_Sedzia_techniczny.mp4"' in cd


def clip_list_key(tab, which):
    from app import services
    from app.db import SessionLocal
    official = tab["cc"] if which == "cc" else tab["u1"]
    with SessionLocal() as db:
        return services.person_key(official.user_id, official.name, services.account_names(db, 1))


def category_named_id(client, name):
    from app.db import SessionLocal
    with SessionLocal() as db:
        return category_named(db, name)
