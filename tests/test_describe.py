from datetime import datetime

import pytest

from app import services
from app.models import Category, Clip
from app.storage import storage
from tests.helpers import category_named, make_match, make_ready_video, mark_periods

JSON = {"Accept": "application/json"}
API = "/api/frontend"


@pytest.fixture()
def setup(db, make_client):
    member_client, member = make_client("referee", name="Rafał Sędzia")
    coach_client, coach = make_client("coach", name="Trener")
    outsider_client, _ = make_client("referee", name="Sędzia Obcy")
    match = make_match(db, officials=(("CC", member), ("U1", "Ewa Druga"), ("U2", "Ula Trzecia")), created_by=coach)
    v1 = mark_periods(db, make_ready_video(db, match, duration=700))
    v2 = mark_periods(db, make_ready_video(db, match, duration=700))

    def clip(video, t, **kw):
        c = Clip(match_id=match.id, video_id=video.id, author_id=coach.id, time_sec=t, **kw)
        db.add(c)
        db.commit()
        return c

    clips = dict(a=clip(v1, 100), b=clip(v1, 40), c=clip(v2, 10), d=clip(v1, 200, described_at=datetime(2026, 10, 29)))
    return dict(match=match, v1=v1, v2=v2, clips=clips, member=member_client, member_user=member,
                coach=coach_client, coach_user=coach, outsider=outsider_client)


def screen(client, match, **params):
    return client.get(f"/matches/{match.id}/describe", params=params, headers=JSON).json()


def queue_ids(data):
    return [item["id"] for item in data["queue"]]


def approve(client, clip, db, official, category="kroki", **extra):
    data = {"official": str(official), "category_id": str(category_named(db, category)) if category else "",
            "description": "", **extra}
    return client.post(f"/clips/{clip.id}/update", data=data, headers=JSON)


def next_after(client, match, clip, **params):
    """The clip the describe screen moves to once `clip` is no longer in the queue."""
    return screen(client, match, clip=clip.id, **params)["next_id"]


def test_queue_is_ordered_by_recording_then_time_and_skips_described(setup):
    s, c = setup, setup["clips"]
    data = screen(s["coach"], s["match"])
    assert queue_ids(data) == [c["b"].id, c["a"].id, c["c"].id]
    assert c["d"].id not in queue_ids(data)
    assert (data["position"], data["length"], data["current"]["id"]) == (1, 3, c["b"].id)


def test_clip_param_selects_current_and_video_scope_limits_queue(setup):
    s, c = setup, setup["clips"]
    data = screen(s["coach"], s["match"], clip=c["a"].id)
    assert (data["position"], data["length"], data["current"]["id"]) == (2, 3, c["a"].id)
    scoped = screen(s["coach"], s["match"], video_id=s["v2"].id)
    assert queue_ids(scoped) == [c["c"].id] and (scoped["position"], scoped["length"]) == (1, 1)
    assert scoped["scope"] == {"id": s["v2"].id, "label": s["v2"].display_name}
    foreign = screen(s["coach"], s["match"], video_id=99999)
    assert len(queue_ids(foreign)) == 3 and foreign["scope"] is None


def test_empty_queue_has_nothing_to_describe(setup, db):
    s = setup
    for clip in s["clips"].values():
        clip.described_at = datetime(2026, 10, 29)
    db.commit()
    data = screen(s["coach"], s["match"])
    assert data["queue"] == [] and data["length"] == 0 and data["current"] is None and len(data["players"]) == 2


def test_proposal_from_notes_is_prefilled_and_marked(setup, db):
    s = setup
    clip = s["clips"]["a"]
    clip.official_id, clip.category_id = s["match"].official("U1").id, category_named(db, "kroki")
    clip.description = "1:40 Ewa kroki"
    db.commit()
    data = screen(s["coach"], s["match"], clip=clip.id)
    assert "pochodzą z notatek" in data["current"]["proposal"]
    assert data["current"]["editor"]["values"] == {
        "official": str(s["match"].official("U1").id), "tag_ids": [], "category_id": str(category_named(db, "kroki")),
        "custom_category": "", "description": "1:40 Ewa kroki"}
    assert [item["id"] for item in data["queue"] if item["proposal"]] == [clip.id]
    clean = screen(s["coach"], s["match"], clip=s["clips"]["b"].id)
    assert clean["current"]["proposal"] == ""


def test_form_lists_crew_and_active_categories(setup, db):
    s = setup
    editor = screen(s["coach"], s["match"])["current"]["editor"]
    assert [o["label"] for o in editor["officials"]] == ["CC · Rafał Sędzia", "U1 · Ewa Druga", "U2 · Ula Trzecia"]
    names = {c["label"] for c in editor["categories"]}
    assert {"kroki", "aut"} <= names
    custom = [c for c in editor["categories"] if c["custom"]]
    assert [c["value"] for c in custom] == [str(category_named(db, "własna"))]


def test_approving_sets_described_at_and_the_screen_moves_to_the_next_undescribed(setup, db):
    s, c = setup, setup["clips"]
    cc = s["match"].official("CC")
    r = approve(s["coach"], c["b"], db, cc.id, description=" Spóźniony gwizdek ")
    assert r.status_code == 204
    db.refresh(c["b"])
    assert c["b"].described_at is not None and c["b"].official_id == cc.id and c["b"].description == "Spóźniony gwizdek"
    assert c["b"].category.name == "kroki" and not c["b"].whole_team
    assert next_after(s["coach"], s["match"], c["b"]) == c["a"].id
    assert approve(s["coach"], c["c"], db, "team").status_code == 204
    assert next_after(s["coach"], s["match"], c["c"]) == c["a"].id
    assert approve(s["coach"], c["a"], db, "team").status_code == 204
    data = screen(s["coach"], s["match"], clip=c["a"].id)
    assert data["next_id"] is None and data["queue"] == []
    db.refresh(c["c"])
    assert c["c"].whole_team and c["c"].official_id is None


def test_first_describer_is_recorded_and_edits_by_others_keep_it(setup, db):
    s, c = setup, setup["clips"]
    cc = s["match"].official("CC")
    approve(s["coach"], c["a"], db, cc.id)
    form = {"official": str(cc.id), "category_id": str(category_named(db, "kroki"))}
    assert s["member"].post(f"/clips/{c['b'].id}/update", data=form, headers=JSON).status_code == 204
    db.refresh(c["a"]), db.refresh(c["b"])
    assert (c["a"].described_by_id, c["b"].described_by_id) == (s["coach_user"].id, s["member_user"].id)
    first = c["a"].described_at
    assert s["member"].post(f"/clips/{c['a'].id}/update", data=form, headers=JSON).status_code == 204
    db.refresh(c["a"])
    assert c["a"].described_by_id == s["coach_user"].id and c["a"].described_at == first


def test_next_after_approving_keeps_video_scope(setup, db):
    s, c = setup, setup["clips"]
    approve(s["coach"], c["b"], db, "team")
    data = screen(s["coach"], s["match"], clip=c["b"].id, video_id=s["v1"].id)
    assert data["next_id"] == c["a"].id and data["scope"]["id"] == s["v1"].id and queue_ids(data) == [c["a"].id]
    approve(s["coach"], c["a"], db, "team")
    data = screen(s["coach"], s["match"], clip=c["a"].id, video_id=s["v1"].id)
    assert data["next_id"] is None and data["queue"] == []


def test_next_goes_forward_in_order_before_wrapping(setup, db):
    s, c = setup, setup["clips"]
    approve(s["coach"], c["a"], db, "team")
    assert next_after(s["coach"], s["match"], c["a"]) == c["c"].id
    approve(s["coach"], c["c"], db, "team")
    assert next_after(s["coach"], s["match"], c["c"]) == c["b"].id


@pytest.mark.parametrize("data, message", [
    ({"official": "", "category": "kroki"}, "Wybierz sędziego"),
    ({"official": "99999", "category": "kroki"}, "Wybierz sędziego"),
    ({"official": "team", "category": None}, "Wybierz kategorię."),
    ({"official": "team", "category": "własna"}, "wpisz jej nazwę"),
    ({"official": "team", "category": "własna", "custom_category": "   "}, "wpisz jej nazwę"),
    ({"official": "team", "category": "własna", "custom_category": "x" * 101}, "najwyżej 100 znaków"),
    ({"official": "team", "category": "kroki", "description": "x" * 2001}, "Opis: najwyżej 2000"),
])
def test_validation_errors_change_nothing(setup, db, data, message):
    s, clip = setup, setup["clips"]["a"]
    data = dict(data)
    r = approve(s["coach"], clip, db, data.pop("official"), data.pop("category"), **data)
    assert r.status_code == 422 and message in r.json()["detail"]
    db.refresh(clip)
    assert clip.described_at is None and clip.category_id is None and not clip.whole_team


def test_editing_a_described_clip_with_invalid_data_is_rejected(setup, db):
    s, d = setup, setup["clips"]["d"]
    r = s["coach"].post(f"/clips/{d.id}/update", data={"official": "", "category_id": ""}, headers=JSON)
    assert r.status_code == 422 and "Wybierz sędziego" in r.json()["detail"]


def test_custom_category_requires_name_and_stores_it(setup, db):
    s, clip = setup, setup["clips"]["a"]
    r = approve(s["coach"], clip, db, "team", "własna", custom_category="  kontakt   z trenerem ")
    assert r.status_code == 204
    db.refresh(clip)
    assert clip.category_label == "kontakt z trenerem" and clip.custom_category == "kontakt z trenerem"
    approve(s["coach"], clip, db, "team", "kroki", custom_category="stara")
    db.refresh(clip)
    assert clip.custom_category is None and clip.category_label == "kroki"


def test_inactive_category_cannot_be_chosen_but_existing_one_stays(setup, db):
    s, clip = setup, setup["clips"]["a"]
    cat = db.get(Category, category_named(db, "aut"))
    cat.is_active = False
    db.commit()
    assert approve(s["coach"], clip, db, "team", "aut").status_code == 422
    assert str(cat.id) not in [c["value"] for c in screen(s["coach"], s["match"], clip=clip.id)["current"]["editor"]["categories"]]
    clip.category_id = cat.id
    db.commit()
    assert approve(s["coach"], clip, db, "team", "aut").status_code == 204
    editor = s["coach"].get(f"{API}/clips/{clip.id}").json()["editor"]
    assert str(cat.id) in [c["value"] for c in editor["categories"]]


def test_clip_from_video_without_period_marks_cannot_be_described(setup, db):
    s = setup
    bare = make_ready_video(db, s["match"], duration=700)
    clip = Clip(match_id=s["match"].id, video_id=bare.id, time_sec=50)
    db.add(clip)
    db.commit()
    r = approve(s["coach"], clip, db, "team")
    assert r.status_code == 422
    assert "Kwarta tego klipu jest nieustalona" in r.json()["detail"] and "brakuje: Q1, Q2, Q3, Q4" in r.json()["detail"]
    db.refresh(clip)
    assert clip.described_at is None
    data = screen(s["coach"], s["match"], clip=clip.id)
    blocker = data["current"]["editor"]["blocker"]
    assert blocker["video_id"] == bare.id and "brakuje: Q1, Q2, Q3, Q4" in blocker["message"]
    assert data["current"]["period"].startswith("kwarta nieustalona")
    item = next(i for i in data["queue"] if i["id"] == clip.id)
    assert item["blocked"] is True and item["period"] == "kwarta nieustalona"
    assert s["coach"].get(f"{API}/clips/{clip.id}").json()["editor"]["blocker"]["video_id"] == bare.id


def test_incomplete_marks_block_even_when_clip_has_a_quarter(setup, db):
    s = setup
    partial = mark_periods(db, make_ready_video(db, s["match"], duration=700), times=(0.0, 300.0), periods=("Q1", "Q2"))
    clip = Clip(match_id=s["match"].id, video_id=partial.id, time_sec=50)
    db.add(clip)
    db.commit()
    assert approve(s["coach"], clip, db, "team").status_code == 422
    # one quarter needs no markers, but a moment before its start is unknown
    single = make_ready_video(db, s["match"], duration=700)
    single.content = "Q2"
    db.commit()
    mark_periods(db, single, times=(100.0,), periods=("Q2",))
    before = Clip(match_id=s["match"].id, video_id=single.id, time_sec=50)
    inside = Clip(match_id=s["match"].id, video_id=single.id, time_sec=150)
    db.add_all([before, inside])
    db.commit()
    r = approve(s["coach"], before, db, "team")
    assert r.status_code == 422 and "wypada przed początkiem pierwszej kwarty" in r.json()["detail"]
    assert approve(s["coach"], inside, db, "team").status_code == 204


def test_clip_with_unset_quarter_can_be_described_after_purge(setup, db):
    """After the full recording is removed the quarters cannot be set, so the description block
    disappears: the clip can be described and its quarter stays unknown (computed from period_marks).
    """
    s = setup
    bare = make_ready_video(db, s["match"], duration=700)
    bare.purged_at = datetime(2026, 11, 1)
    clip = Clip(match_id=s["match"].id, video_id=bare.id, time_sec=50)
    db.add(clip)
    db.commit()
    assert services.describe_block(clip) is None
    data = screen(s["coach"], s["match"], clip=clip.id)
    assert data["current"]["editor"]["blocker"] is None and "kwarta nieustalona" in data["current"]["period"]
    assert approve(s["coach"], clip, db, "team").status_code == 204
    db.refresh(clip)
    assert clip.described_at is not None and services.period_short(bare.marks, clip.time_sec) == "nieustalona"


def test_editing_a_described_clip_whose_quarters_vanished_is_blocked(setup, db):
    s, d = setup, setup["clips"]["d"]
    db.delete(s["v1"].marks[0])
    db.commit()
    assert approve(s["coach"], d, db, "team").status_code == 422


def test_skip_targets_follow_the_queue_and_change_nothing(setup, db):
    s, c = setup, setup["clips"]
    assert next_after(s["coach"], s["match"], c["b"]) == c["a"].id
    assert next_after(s["coach"], s["match"], c["c"]) == c["b"].id
    db.refresh(c["b"])
    assert c["b"].described_at is None
    for key in ("a", "c"):
        c[key].described_at = datetime(2026, 10, 29)
    db.commit()
    assert screen(s["coach"], s["match"])["next_id"] is None


def test_delete_marker_removes_file_and_the_screen_moves_on(setup, db):
    s, c = setup, setup["clips"]
    c["b"].clip_path, c["b"].status = "clips/b.mp4", "cut"
    with storage.open_write("clips/b.mp4") as fh:
        fh.write(b"x")
    db.commit()
    ids = {k: v.id for k, v in c.items()}
    assert screen(s["coach"], s["match"], clip=ids["b"])["current"]["can_delete"] is True
    assert next_after(s["coach"], s["match"], c["b"]) == ids["a"]
    assert s["coach"].post(f"/clips/{ids['b']}/delete", headers=JSON).status_code == 204
    db.expire_all()
    assert db.get(Clip, ids["b"]) is None and not storage.exists("clips/b.mp4")
    assert queue_ids(screen(s["coach"], s["match"], video_id=s["v1"].id)) == [ids["a"]]
    assert s["coach"].post(f"/clips/{ids['a']}/delete", headers=JSON).status_code == 204
    assert queue_ids(screen(s["coach"], s["match"], video_id=s["v1"].id)) == []
    assert s["coach"].post(f"/clips/{ids['c']}/delete", headers=JSON).status_code == 204
    db.expire_all()
    assert db.get(Clip, ids["a"]) is None and db.get(Clip, ids["c"]) is None and db.get(Clip, ids["d"]) is not None


def test_edit_keeps_first_described_at_and_changes_download_name(setup, db):
    s, d = setup, setup["clips"]["d"]
    cc = s["match"].official("CC")
    d.clip_path, d.status = "clips/d.mp4", "cut"
    with storage.open_write(d.clip_path) as fh:
        fh.write(b"x")
    db.commit()
    first = d.described_at
    r = s["coach"].post(f"/clips/{d.id}/update", headers=JSON,
                        data={"official": str(cc.id), "category_id": str(category_named(db, "blok / szarża"))})
    assert r.status_code == 204
    db.refresh(d)
    assert d.described_at == first
    cd = s["coach"].get(f"/clips/{d.id}/download").headers["content-disposition"]
    assert 'filename="II-liga_Sedzia_blok-szarza.mp4"' in cd
    s["coach"].post(f"/clips/{d.id}/update", headers=JSON, data={
        "official": "team", "category_id": str(category_named(db, "własna")), "custom_category": "Zażalenie / trener!"})
    cd = s["coach"].get(f"/clips/{d.id}/download").headers["content-disposition"]
    assert 'filename="II-liga_zespol_Zazalenie-trener.mp4"' in cd


def test_preview_is_the_clip_file_when_cut_and_a_draft_while_queued(setup, db):
    s, c = setup, setup["clips"]
    draft = screen(s["coach"], s["match"], clip=c["b"].id)["current"]["preview"]
    assert draft == {"kind": "draft", "src": f"/videos/{s['v1'].id}/stream", "start": 25.0, "end": 55.0}
    c["b"].clip_path, c["b"].status, c["b"].clip_version = "clips/b.mp4", "cut", 2
    with storage.open_write("clips/b.mp4") as fh:
        fh.write(b"x")
    db.commit()
    cut = screen(s["coach"], s["match"], clip=c["b"].id)["current"]["preview"]
    assert cut == {"kind": "file", "src": f"/clips/{c['b'].id}/file?v=2"}


def test_draft_is_clamped_at_the_start_of_the_recording(setup):
    s = setup
    preview = screen(s["coach"], s["match"], clip=s["clips"]["c"].id)["current"]["preview"]
    assert preview["start"] == 0.0 and preview["end"] == 25.0


def test_cut_error_offers_recut_or_just_delete(setup, db):
    s, c = setup, setup["clips"]
    c["b"].status, c["b"].error = "error", "ffmpeg: coś poszło nie tak"
    c["a"].status, c["a"].error = "error", "Moment poza nagraniem: 99:00 (nagranie trwa 10:00)"
    db.commit()
    problem = screen(s["coach"], s["match"], clip=c["b"].id)["current"]["problem"]
    assert problem == {"message": "Nie udało się wyciąć klipu: ffmpeg: coś poszło nie tak", "can_recut": True}
    outside = screen(s["coach"], s["match"], clip=c["a"].id)["current"]
    assert "Moment poza nagraniem" in outside["problem"]["message"] and outside["problem"]["can_recut"] is False
    assert "Usuń ten znacznik" in outside["problem"]["message"] and outside["can_delete"] is True


def test_describe_screen_needs_permission_to_manage_clips(setup, make_client):
    s = setup
    assert s["member"].get(f"/matches/{s['match'].id}/describe", headers=JSON).status_code == 200
    assert s["coach"].get(f"/matches/{s['match'].id}/describe", headers=JSON).status_code == 200
    assert s["outsider"].get(f"/matches/{s['match'].id}/describe", headers=JSON).status_code == 403
    plain, _ = make_client()
    assert plain.get(f"/matches/{s['match'].id}/describe", headers=JSON).status_code == 403
    assert s["coach"].get("/matches/9999/describe", headers=JSON).status_code == 404


def test_outsider_gets_403_on_every_describe_write_route(setup, db):
    s, c = setup, setup["clips"]["a"]
    out = s["outsider"]
    data = {"official": "team", "category_id": str(category_named(db, "aut"))}
    assert out.post(f"/clips/{c.id}/update", data=data, headers=JSON).status_code == 403
    assert out.post(f"/clips/{c.id}/delete", headers=JSON).status_code == 403
    assert out.post(f"/clips/{c.id}/recut", headers=JSON).status_code == 403
    db.refresh(c)
    assert c.described_at is None and db.get(Clip, c.id) is not None


def test_crew_referee_describes_but_deletes_only_own_markers(setup, db):
    s, c = setup, setup["clips"]
    assert approve(s["member"], c["a"], db, "team").status_code == 204
    assert s["member"].post(f"/clips/{c['b'].id}/delete", headers=JSON).status_code == 403
    assert screen(s["member"], s["match"], clip=c["b"].id)["current"]["can_delete"] is False
    db.expire_all()
    assert db.get(Clip, c["b"].id) is not None


def test_writes_require_csrf_and_login(setup, anon_client, db):
    c = setup["clips"]["a"]
    assert anon_client.post(f"/clips/{c.id}/update", data={"official": "team"}, headers=JSON).status_code == 401
    no_csrf = setup["coach"]
    del no_csrf.headers["X-CSRF-Token"]
    assert no_csrf.post(f"/clips/{c.id}/update", data={"official": "team"}, headers=JSON).status_code == 403


class Fake:
    def __init__(self, id, video_id, time_sec):
        self.id, self.video_id, self.time_sec = id, video_id, time_sec


def test_next_in_queue_and_neighbours():
    a, b, c, d = Fake(1, 1, 10), Fake(2, 1, 50), Fake(3, 2, 5), Fake(4, 2, 80)
    assert services.next_in_queue([d, a, c, b], a).id == 2
    assert services.next_in_queue([d, a, c, b], b).id == 3
    assert services.next_in_queue([d, a, c, b], d).id == 1
    assert services.next_in_queue([a], a) is None and services.next_in_queue([], None) is None
    assert services.next_in_queue([c, d], b).id == 3
    assert [x.id if x else None for x in services.neighbours([a, b, c, d], b)] == [1, 3]
    assert [x.id if x else None for x in services.neighbours([a, b, c, d], a)] == [None, 2]
    assert [x.id if x else None for x in services.neighbours([a, c], b)] == [1, 3]
    assert [x.id if x else None for x in services.neighbours([], b)] == [None, None]


def test_json_screen_lists_the_queue_and_what_the_vue_screen_may_do(setup):
    s, c = setup, setup["clips"]
    data = screen(s["coach"], s["match"], clip=c["a"].id)
    assert [item["id"] for item in data["queue"]] == [c["b"].id, c["a"].id, c["c"].id]
    first = data["queue"][0]
    assert first["time"] == "0:40" and first["video"] == s["v1"].display_name and first["blocked"] is False
    assert first["status"] == "new" and first["status_label"] == "nowy" and first["proposal"] is False
    assert data["position"] == 2 and data["current"]["can_delete"] is True
    assert data["current"]["video_id"] == s["v1"].id and data["current"]["period"].startswith("Q")
    assert [p["value"] for p in data["players"]] == [str(s["v1"].id), str(s["v2"].id)] and data["scope"] is None
    scoped = screen(s["coach"], s["match"], video_id=s["v2"].id)
    assert [item["id"] for item in scoped["queue"]] == [c["c"].id]
    assert scoped["scope"] == {"id": s["v2"].id, "label": s["v2"].display_name}


def test_json_can_delete_follows_the_permission_and_recut_is_offered_for_a_cut_error(setup, db):
    s, c = setup, setup["clips"]
    assert screen(s["coach"], s["match"], clip=c["a"].id)["current"]["can_delete"] is True
    c["a"].status, c["a"].error = "error", "ffmpeg padł"
    db.commit()
    problem = screen(s["coach"], s["match"], clip=c["a"].id)["current"]["problem"]
    assert problem["can_recut"] is True and "ffmpeg padł" in problem["message"]
    other = s["member"].get(f"/matches/{s['match'].id}/describe", headers=JSON)
    assert other.status_code == 200 and other.json()["queue"] and other.json()["current"]["can_delete"] is False
