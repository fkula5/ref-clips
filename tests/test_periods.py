import pytest
from sqlalchemy import select

from app import services
from app.models import PeriodMark, Video
from tests.helpers import make_match, make_ready_video


def pm(period, t):
    return PeriodMark(period=period, time_sec=t)


def ready(db, content, duration=4000.0, match=None):
    video = make_ready_video(db, match or make_match(db), duration=duration)
    video.content = content
    db.commit()
    return video


def set_mark(client, video, t, period=None):
    body = {"time_sec": t, **({"period": period} if period else {})}
    return client.post(f"/api/videos/{video.id}/marks", json=body)


@pytest.mark.parametrize("content,marked,expected", [
    ("full", [], "Q1"),
    ("full", ["Q1"], "Q2"),
    ("full", ["Q1", "Q3"], "Q2"),
    ("full", ["Q1", "Q2", "Q3", "Q4"], "OT1"),
    ("full", ["Q1", "Q2", "Q3", "Q4", "OT1", "OT2", "OT3"], None),
    ("Q1,Q2", [], "Q1"),
    ("Q1,Q2", ["Q1"], "Q2"),
    ("Q3,Q4", [], "Q3"),
    ("Q3,Q4", ["Q3"], "Q4"),
    ("Q2,Q4", ["Q4"], "Q2"),
    ("Q3,Q4", ["Q3", "Q4"], None),
    ("Q3", [], "Q3"),
    ("Q3", ["Q3"], "Q3"),
    ("OT1", ["OT1"], "OT1"),
    (None, [], "Q1"),
])
def test_next_period_follows_content_declaration(content, marked, expected):
    assert services.next_period([pm(p, i * 10) for i, p in enumerate(marked)], content) == expected


def test_allowed_and_required_periods():
    assert services.allowed_periods("full") == ["Q1", "Q2", "Q3", "Q4", "OT1", "OT2", "OT3"]
    assert services.allowed_periods("Q2,Q3") == ["Q2", "Q3"] and services.allowed_periods("Q4") == ["Q4"]
    assert services.required_periods("full") == ["Q1", "Q2", "Q3", "Q4"]
    assert services.required_periods("Q2,Q3") == ["Q2", "Q3"] and services.required_periods("Q4") == []


def test_default_period_for_full_match_then_overtime(client, db):
    video = ready(db, "full")
    got = [set_mark(client, video, t).json()["period"] for t in (10, 1000, 2000, 3000, 3500)]
    assert got == ["Q1", "Q2", "Q3", "Q4", "OT1"]


def test_default_period_for_several_quarters_only_declared(client, db):
    video = ready(db, "Q2,Q3")
    assert set_mark(client, video, 10).json()["period"] == "Q2"
    state = set_mark(client, video, 900).json()
    assert state["period"] == "Q3" and state["next_period"] is None and state["missing_periods"] == []
    r = set_mark(client, video, 1500)
    assert r.status_code == 422 and "Wszystkie kwarty" in r.json()["detail"]


def test_single_quarter_mark_moves_the_automatic_one(client, db):
    match = make_match(db)
    video = ready(db, "Q3", match=match)
    video.marks.append(pm("Q3", 0.0))
    db.commit()
    state = set_mark(client, video, 95).json()
    assert state["period"] == "Q3" and [(m["period"], m["time_sec"]) for m in state["marks"]] == [("Q3", 95)]
    assert state["single_period"] is True
    mark_id = state["marks"][0]["id"]
    r = client.delete(f"/api/marks/{mark_id}")
    assert r.status_code == 409 and "przesuń" in r.json()["detail"]


@pytest.mark.parametrize("content,period", [("Q3", "Q1"), ("Q1,Q2", "Q3"), ("Q1,Q2", "OT1"), ("full", "OT4")])
def test_period_outside_declaration_is_refused(client, db, content, period):
    video = ready(db, content)
    r = set_mark(client, video, 100, period)
    assert r.status_code == 422
    assert db.scalar(select(PeriodMark)) is None
    if period != "OT4":
        assert "deklaracji" in r.json()["detail"]


def test_full_match_allows_q1_to_q4_and_ot1_to_ot3(client, db):
    video = ready(db, "full")
    for i, period in enumerate(["Q1", "Q2", "Q3", "Q4", "OT1", "OT2", "OT3"]):
        assert set_mark(client, video, 100 + i * 100, period).status_code == 200, period


def test_periods_must_be_in_chronological_order(client, db):
    video = ready(db, "full")
    assert set_mark(client, video, 1000, "Q2").status_code == 200
    r = set_mark(client, video, 500, "Q3")
    assert r.status_code == 422 and "Q3 nie może zaczynać się przed Q2" in r.json()["detail"]
    r = set_mark(client, video, 1000, "Q3")
    assert r.status_code == 422
    r = set_mark(client, video, 1500, "Q1")
    assert r.status_code == 422 and "Q1 nie może zaczynać się po Q2" in r.json()["detail"]
    assert set_mark(client, video, 400, "Q1").status_code == 200
    assert set_mark(client, video, 1800, "Q3").status_code == 200
    assert set_mark(client, video, 2000, "Q2").status_code == 422
    assert set_mark(client, video, 300, "Q2").status_code == 422
    assert set_mark(client, video, 1200, "Q2").status_code == 200


def test_one_mark_per_period_and_time_must_be_inside_recording(client, db):
    video = ready(db, "full", duration=600)
    first = set_mark(client, video, 100, "Q1").json()
    again = set_mark(client, video, 150, "Q1").json()
    assert [(m["period"], m["time_sec"]) for m in again["marks"]] == [("Q1", 150)]
    assert again["marks"][0]["id"] == first["marks"][0]["id"]
    assert len(db.scalars(select(PeriodMark)).all()) == 1
    assert set_mark(client, video, 9000, "Q2").status_code == 422


def test_period_marks_permissions(make_client, db):
    ref_client, ref = make_client("referee")
    video = ready(db, "full", match=make_match(db, officials=(("CC", ref), ("U1", "Kasia Żółć"))))
    outsider, _ = make_client("referee")
    assert set_mark(outsider, video, 10).status_code == 403
    assert set_mark(ref_client, video, 10).status_code == 200


def test_state_lists_periods_with_marks(client, db):
    video = ready(db, "Q1,Q2")
    set_mark(client, video, 20, "Q2")
    state = client.get(f"/api/videos/{video.id}/state").json()
    assert [(p["period"], p["required"], bool(p["mark"])) for p in state["periods"]] == [
        ("Q1", True, False), ("Q2", True, True)]
    assert state["missing_periods"] == ["Q1"] and state["next_period"] == "Q1"
    assert state["content_label"] == "kwarty Q1, Q2"


def missing_on_match_page(client, match):
    videos = client.get(f"/api/frontend/matches/{match.id}").json()["videos"]
    return {video["id"]: video["missing_periods"] for video in videos}


def test_match_detail_lists_missing_quarter_marks_until_they_are_set(client, db):
    match = make_match(db)
    video = ready(db, "Q1,Q2", match=match)
    assert missing_on_match_page(client, match) == {video.id: ["Q1", "Q2"]}
    set_mark(client, video, 10, "Q1")
    assert missing_on_match_page(client, match) == {video.id: ["Q2"]}
    set_mark(client, video, 900, "Q2")
    assert missing_on_match_page(client, match) == {video.id: []}


def test_no_missing_marks_for_single_quarter_converting_or_purged_video(client, db):
    match = make_match(db)
    single = ready(db, "Q2", match=match)
    converting = ready(db, "full", match=match)
    converting.status = "processing"
    purged = ready(db, "full", match=match)
    purged.proxy_path, purged.purged_at = None, services.utcnow()
    db.commit()
    assert missing_on_match_page(client, match) == {single.id: [], converting.id: [], purged.id: []}


def test_player_state_reports_missing_marks_until_they_are_set(client, db):
    video = ready(db, "Q1,Q2")
    assert client.get(f"/api/videos/{video.id}/state").json()["missing_periods"] == ["Q1", "Q2"]
    set_mark(client, video, 10, "Q1")
    set_mark(client, video, 500, "Q2")
    assert client.get(f"/api/videos/{video.id}/state").json()["missing_periods"] == []


JSON = {"Accept": "application/json"}


def edit(client, video, **form):
    return client.post(f"/videos/{video.id}/update", data=form, headers=JSON)


def marked_video(db):
    video = ready(db, "full")
    for period, t in (("Q1", 10), ("Q2", 900), ("Q3", 1800), ("Q4", 2700)):
        video.marks.append(pm(period, t))
    db.commit()
    return video


def periods_of(db, video):
    db.expire_all()
    return sorted(m.period for m in db.get(Video, video.id).marks)


def test_changing_declaration_warns_before_removing_marks(client, db):
    video = marked_video(db)
    r = edit(client, video, content_kind="multi", periods=["Q1", "Q2"])
    assert r.status_code == 200
    warnings = r.json()["warnings"]
    assert len(warnings) == 2
    assert "Q3 (początek w 30:00)" in warnings[0] and "Q4 (początek w 45:00)" in warnings[1]
    assert periods_of(db, video) == ["Q1", "Q2", "Q3", "Q4"]
    assert db.get(Video, video.id).content == "full"
    token = r.json()["confirm"]
    wrong = edit(client, video, content_kind="multi", periods=["Q1", "Q2", "Q3"], confirm_marks=token)
    assert wrong.status_code == 200 and "confirm" in wrong.json()
    assert periods_of(db, video) == ["Q1", "Q2", "Q3", "Q4"]
    r = edit(client, video, content_kind="multi", periods=["Q1", "Q2"], confirm_marks=token)
    assert r.status_code == 200 and r.json() == {"match_id": video.match_id}
    assert periods_of(db, video) == ["Q1", "Q2"] and db.get(Video, video.id).content == "Q1,Q2"


def test_confirmation_cannot_be_forged_without_the_warning(client, db):
    video = marked_video(db)
    r = edit(client, video, content_kind="multi", periods=["Q1", "Q2"], confirm_marks="1")
    assert r.status_code == 200 and "confirm" in r.json()
    assert periods_of(db, video) == ["Q1", "Q2", "Q3", "Q4"]


def test_switching_to_one_quarter_warns_about_the_other_marks(client, db):
    video = marked_video(db)
    r = edit(client, video, content_kind="Q2")
    assert r.status_code == 200
    warnings = r.json()["warnings"]
    assert len(warnings) == 3
    assert "Q1 (początek w 0:10)" in warnings[0] and "Q4 (początek" in warnings[2]
    assert not any(w.startswith("Q2") for w in warnings)
    token = r.json()["confirm"]
    assert edit(client, video, content_kind="Q2", confirm_marks=token).json() == {"match_id": video.match_id}
    db.expire_all()
    assert [(m.period, m.time_sec) for m in db.get(Video, video.id).marks] == [("Q2", 900)]


def test_no_warning_when_nothing_is_removed(client, db):
    video = marked_video(db)
    assert edit(client, video, content_kind="full", label="Zmieniona").json() == {"match_id": video.match_id}
    assert periods_of(db, video) == ["Q1", "Q2", "Q3", "Q4"]
    single = ready(db, "full")
    assert "confirm" not in edit(client, single, content_kind="Q2").json()
    assert "confirm" not in edit(client, single, content_kind="multi", periods=["Q3", "Q4"]).json()
    assert periods_of(db, single) == []


def test_edit_form_reports_the_current_declaration(client, db):
    video = ready(db, "Q1,Q2")
    video.label = "Etykieta X"
    db.commit()
    form = client.get(f"/videos/{video.id}/edit", headers=JSON).json()
    assert form["label"] == "Etykieta X" and form["kind"] == "multi" and form["checked"] == ["Q1", "Q2"]


def test_plan_content_change_unit(db):
    video = marked_video(db)
    plan = services.plan_content_change(video, "Q2,Q3")
    assert [m.period for m in plan.removed] == ["Q1", "Q4"] and plan.needs_confirmation
    assert not services.plan_content_change(video, "full").needs_confirmation
    plan = services.plan_content_change(ready(db, "full"), "Q3")
    assert plan.add_default == "Q3" and not plan.removed
