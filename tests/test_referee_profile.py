from datetime import date, timedelta
from types import SimpleNamespace

import pytest

from app import config, feedback, groups, referee_profile, share
from app.models import Clip, GroupMember, SelfAssessment, Sheet, TrainingSet
from app.storage import storage
from app.timeutil import utcnow
from tests.helpers import JSON, category_named, make_match, make_ready_video, make_user

TODAY = date.today()


def ago(days: int) -> date:
    return TODAY - timedelta(days=days)


@pytest.fixture()
def w(db, make_client):
    """`ref` is the profile's subject, in the group `g` led by `coach`; `coach2` leads nothing. Matches:
    m1 (10 days ago, CC ref), m2 (60 days ago, U1 ref), m3 (500 days ago, CC ref) and m4 (10 days ago, only
    `ref2`).
    """
    clients, users = {}, {}
    for name, role in {"coach": "coach", "coach2": "coach", "admin": "admin", "ref": "referee",
                       "ref2": "referee"}.items():
        clients[name], users[name] = make_client(role, name=f"Osoba {name}", email=f"{name}@sekret.example")
    group = groups.create_group(db, users["coach"], "Grupa Alfa", "")
    group.members.append(GroupMember(user_id=users["ref"].id, role="referee"))
    db.commit()
    matches = {}
    for key, day, crew in (("m1", 10, (("CC", users["ref"]), ("U1", "Kasia Żółć"))),
                           ("m2", 60, (("CC", users["ref2"]), ("U1", users["ref"]))),
                           ("m3", 500, (("CC", users["ref"]), ("U1", users["ref2"]))),
                           ("m4", 10, (("CC", users["ref2"]), ("U1", "Jan Obcy")))):
        match = make_match(db, officials=crew, created_by=users["coach"])
        match.date = ago(day)
        match.team_a_name = f"Dom {key}"
        matches[key] = (match, make_ready_video(db, match))
    db.commit()
    world = SimpleNamespace(c=clients, u=users, g=group, db=db, m={k: v[0] for k, v in matches.items()},
                            v={k: v[1] for k, v in matches.items()})

    def clip(match, function="CC", category="kroki", *, whole_team=False, description="Opis", at=None):
        row = Clip(match_id=world.m[match].id, video_id=world.v[match].id, author_id=users["coach"].id,
                   time_sec=10.0, official_id=world.m[match].official(function).id if function else None,
                   whole_team=whole_team, category_id=category_named(db, category) if category else None,
                   description=description, status="cut", described_at=utcnow(), created_at=at or utcnow())
        db.add(row)
        db.commit()
        row.clip_path, row.clip_version = f"clips/{row.id}_v1.mp4", 1
        with storage.open_write(row.clip_path) as fh:
            fh.write(b"x" * 64)
        db.commit()
        return row

    def rate(clip_row, who, verdict, comment=""):
        rating = feedback.save_own_rating(db, clip_row, users[who].id, verdict, comment,
                                          workspace_id=clip_row.match.workspace_id)
        db.commit()
        return rating

    def comment(clip_row, who, body):
        row = feedback.create_comment(db, users[who].id, body, clip_id=clip_row.id,
                                      workspace_id=clip_row.match.workspace_id)
        db.commit()
        return row

    world.clip, world.rate, world.comment = clip, rate, comment
    return world


def profile(w, viewer="coach", who="ref", status=200, **params):
    r = w.c[viewer].get(f"/referees/{w.u[who].id}", params=params, headers=JSON)
    assert r.status_code == status, r.text[:300]
    return r.json()


def clips_api(w, viewer="coach", **params):
    r = w.c[viewer].get("/api/frontend/clips", params=params)
    assert r.status_code == 200, r.text[:300]
    return r.json()


def clip_ids(data) -> set[int]:
    return {item["id"] for item in data["items"]}


def match_ids(data) -> list[int]:
    return [row["id"] for row in data["matches"]]


def category_row(data, name):
    return next(row for row in data["categories"] if row["name"] == name)


def counts(tally):
    return {"clips": tally["clips"], **tally["verdicts"], "unrated": tally["unrated"]}


# --- access -----------------------------------------------------------------------------------------

@pytest.mark.parametrize("viewer", ["ref", "ref2", "coach", "coach2", "admin"])
def test_every_logged_in_user_opens_any_referee_profile(w, viewer):
    data = profile(w, viewer)
    assert data["name"] == "Osoba ref" and data["person"] == f"u{w.u['ref'].id}"


def test_anonymous_user_is_refused(w, anon_client):
    assert anon_client.get(f"/referees/{w.u['ref'].id}", headers=JSON).status_code == 401


def test_only_referee_accounts_have_a_profile(w, db, make_client):
    profile(w, who="coach", status=404)
    profile(w, who="admin", status=404)
    assert w.c["coach"].get("/referees/99999", headers=JSON).status_code == 404
    both_client, both = make_client("coach", "referee", name="Trener i sędzia")
    assert w.c["coach"].get(f"/referees/{both.id}", headers=JSON).json()["name"] == "Trener i sędzia"


def test_inactive_referee_still_has_a_profile_marked_inactive(w, db):
    old = make_user(db, ("referee",), email="old@example.com", name="Były Sędzia", active=False)
    match = make_match(db, officials=(("CC", old), ("U1", "Ktoś")))
    r = w.c["coach"].get(f"/referees/{old.id}", params={"range": "all"}, headers=JSON)
    assert r.status_code == 200 and r.json()["name"] == "Były Sędzia" and r.json()["active"] is False
    assert match_ids(r.json()) == [match.id]
    assert profile(w)["active"] is True


# --- counts and links --------------------------------------------------------------------------------

def test_category_table_counts_clips_by_verdict_and_matches_the_clip_list_it_links_to(w):
    a = w.clip("m1", category="kroki")
    b = w.clip("m1", category="kroki")
    c = w.clip("m2", "U1", category="kroki")
    d = w.clip("m1", category="osobisty")
    other = w.clip("m4", category="kroki")  # another referee's clip
    team = w.clip("m1", None, category="kroki", whole_team=True)
    w.rate(a, "coach", "correct")
    w.rate(a, "coach2", "incorrect")  # two verdicts on one clip: it counts under both
    w.rate(c, "coach", "incorrect")
    w.rate(d, "coach", "correct")
    w.rate(other, "coach", "debatable")
    w.rate(team, "coach", "debatable")

    data = profile(w, range="all")
    kroki = category_row(data, "kroki")
    assert counts(kroki["tally"]) == {"clips": 3, "correct": 1, "incorrect": 2, "debatable": 0, "unrated": 1}

    person = f"u{w.u['ref'].id}"
    expected = {  # the filters the profile links to -> clips the list must show for them
        "": {a.id, b.id, c.id},
        "correct": {a.id},
        "incorrect": {a.id, c.id},
        "debatable": set(),
        "none": {b.id},
    }
    for rating, ids in expected.items():
        params = {"person": person, "category_id": kroki["id"], **({"rating": rating} if rating else {})}
        assert clip_ids(clips_api(w, **params)) == ids, rating


@pytest.mark.parametrize("period", ["30", "90", "season", "all"])
def test_every_number_in_the_tables_matches_the_list_it_links_to(w, period):
    clips = [w.clip("m1"), w.clip("m1", category="osobisty"), w.clip("m2", "U1", category="3 s"), w.clip("m3"),
             w.clip("m1", category=None)]
    for i, row in enumerate(clips[:4]):
        w.rate(row, "coach", ("correct", "incorrect", "debatable", "correct")[i])
    w.rate(clips[1], "coach2", "debatable")
    data = profile(w, range=period)
    assert bool(data["since"]) is (period != "all")
    base = {"person": data["person"], **({"since": data["since"]} if data["since"] else {})}
    tallies = [({}, data["total"])]
    tallies += [({"match_id": row["id"]}, row["tally"]) for row in data["matches"]]
    tallies += [({"category_id": row["id"]}, row["tally"]) for row in data["categories"]]
    assert len(tallies) > 3
    for filters, tally in tallies:
        assert clips_api(w, **base, **filters)["total"] == tally["clips"], filters
        for verdict, number in tally["verdicts"].items():
            assert clips_api(w, **base, **filters, rating=verdict)["total"] == number, (filters, verdict)
        assert clips_api(w, **base, **filters, rating="none")["total"] == tally["unrated"], filters
    assert data["total"]["clips"] - sum(r["tally"]["clips"] for r in data["categories"]) == data["uncategorised"]


def test_profile_reports_the_start_of_the_period(w):
    w.clip("m1")
    assert profile(w, range="30")["since"] == referee_profile.period_start("30").isoformat()
    assert profile(w, range="all")["since"] == ""
    assert profile(w, range="all")["total"]["clips"] == 1


def test_match_table_has_one_row_per_match_newest_first_with_crew_function(w):
    a, b = w.clip("m1"), w.clip("m1")
    w.clip("m2", "U1")
    w.rate(a, "coach", "correct")
    w.rate(b, "coach", "incorrect")
    w.rate(b, "coach2", "debatable")
    w.clip("m4")
    data = profile(w, range="all")
    assert match_ids(data) == [w.m["m1"].id, w.m["m2"].id, w.m["m3"].id]
    rows = data["matches"]
    assert [r["function"] for r in rows] == ["CC", "U1", "CC"]
    assert [r["tally"]["clips"] for r in rows] == [2, 1, 0]
    assert [r["tally"]["rated"] for r in rows] == [2, 0, 0]
    assert {k: rows[0]["tally"]["verdicts"][k] for k in ("correct", "incorrect", "debatable")} == {
        "correct": 1, "incorrect": 1, "debatable": 1}
    assert w.m["m4"].id not in match_ids(data) and rows[0]["level"] == "II liga"
    assert data["match_count"] == 3


def test_a_typed_name_equal_to_the_account_name_counts_for_the_account(w, db):
    match = make_match(db, officials=(("CC", "osoba REF"), ("U1", "Ktoś")))  # same normalised name as "Osoba ref"
    match.date = ago(5)
    video = make_ready_video(db, match)
    db.add(Clip(match_id=match.id, video_id=video.id, author_id=w.u["coach"].id, time_sec=3.0,
                official_id=match.official("CC").id, category_id=category_named(db, "kroki"), status="cut"))
    db.commit()
    data = profile(w)
    assert match.id in match_ids(data) and data["total"]["clips"] == 1


def test_matches_are_paginated(w, monkeypatch):
    monkeypatch.setattr(config, "MATCH_PAGE_SIZE", 2)
    first = profile(w, range="all")
    assert match_ids(first) == [w.m["m1"].id, w.m["m2"].id] and (first["page"], first["pages"]) == (1, 2)
    second = profile(w, range="all", page="2")
    assert match_ids(second) == [w.m["m3"].id] and (second["page"], second["pages"]) == (2, 2)
    assert second["match_count"] == 3


# --- period ------------------------------------------------------------------------------------------

def test_period_filter_limits_matches_counts_clips_ratings_and_comments(w):
    recent, middle, old = w.clip("m1"), w.clip("m2", "U1"), w.clip("m3")
    for clip, text in ((recent, "nowy"), (middle, "średni"), (old, "stary")):
        w.rate(clip, "coach", "correct", f"ocena-{text}")
        w.comment(clip, "coach2", f"komentarz-{text}")

    def shown(period):
        data = profile(w, range=period)
        return ({m for m in "m1 m2 m3".split() if w.m[m].id in match_ids(data)},
                {t for t in ("nowy", "średni", "stary") if any(f"ocena-{t}" == r["text"] for r in data["ratings"])},
                {t for t in ("nowy", "średni", "stary") if any(f"komentarz-{t}" == c["text"] for c in data["comments"])},
                data["total"]["clips"])

    assert shown("30") == ({"m1"}, {"nowy"}, {"nowy"}, 1)
    assert shown("90") == ({"m1", "m2"}, {"nowy", "średni"}, {"nowy", "średni"}, 2)
    assert shown("all") == ({"m1", "m2", "m3"}, {"nowy", "średni", "stary"}, {"nowy", "średni", "stary"}, 3)
    assert shown("garbage") == shown(referee_profile.DEFAULT_PERIOD)
    assert profile(w, range="garbage")["period"] == referee_profile.DEFAULT_PERIOD


def test_season_starts_in_august():
    assert referee_profile.period_start("season", date(2026, 11, 22)) == date(2026, 8, 1)
    assert referee_profile.period_start("season", date(2027, 3, 1)) == date(2026, 8, 1)
    assert referee_profile.period_start("season", date(2027, 8, 1)) == date(2027, 8, 1)
    assert referee_profile.period_start("30", date(2026, 11, 22)) == date(2026, 10, 23)
    assert referee_profile.period_start("all", date(2026, 11, 22)) is None


# --- recent clips, ratings and comments ----------------------------------------------------------------

def test_recent_lists_show_latest_first_limited_to_the_recent_limit(w, monkeypatch):
    monkeypatch.setattr(referee_profile, "RECENT_LIMIT", 2)
    clips = [w.clip("m1", at=utcnow() - timedelta(minutes=10 - i)) for i in range(3)]
    for i, clip in enumerate(clips):
        w.rate(clip, "coach", "incorrect", f"uwaga {i}")
        w.comment(clip, "coach2", f"pytanie {i}")
    data = profile(w)
    assert [c["id"] for c in data["clips"]] == [clips[2].id, clips[1].id]
    assert [(r["text"], r["clip_id"], r["author"]) for r in data["ratings"]] == [
        ("uwaga 2", clips[2].id, "Osoba coach"), ("uwaga 1", clips[1].id, "Osoba coach")]
    assert [(c["text"], c["clip_id"], c["author"]) for c in data["comments"]] == [
        ("pytanie 2", clips[2].id, "Osoba coach2"), ("pytanie 1", clips[1].id, "Osoba coach2")]


def test_ratings_and_comments_of_other_referees_clips_are_not_listed(w):
    mine, other = w.clip("m1"), w.clip("m4")
    w.rate(mine, "coach", "correct", "dla-mnie")
    w.rate(other, "coach", "correct", "dla-innego")
    w.comment(other, "coach2", "komentarz-innego")
    data = profile(w)
    assert [r["text"] for r in data["ratings"]] == ["dla-mnie"] and data["comments"] == []


# --- visibility --------------------------------------------------------------------------------------

@pytest.mark.parametrize("viewer", ["ref", "ref2", "coach", "coach2", "admin"])
def test_profile_only_shows_what_the_clip_list_and_clip_pages_show_to_that_viewer(w, viewer):
    clips = [w.clip("m1"), w.clip("m2", "U1", category="3 s")]
    for i, clip in enumerate(clips):
        w.rate(clip, "coach", "debatable", f"widoczna-ocena-{i}")
        w.comment(clip, "ref2", f"widoczny-komentarz-{i}")
    data = profile(w, viewer, range="all")
    listed = clip_ids(clips_api(w, viewer, person=data["person"]))
    assert {c["id"] for c in data["clips"]} <= listed == {c.id for c in clips}
    for i, clip in enumerate(clips):
        r = w.c[viewer].get(f"/api/frontend/clips/{clip.id}")
        detail = r.json()
        assert f"widoczna-ocena-{i}" in [x["text"] for x in detail["ratings"]]
        assert f"widoczny-komentarz-{i}" in [x["text"] for x in detail["comments"]]
        assert f"widoczna-ocena-{i}" in [x["text"] for x in data["ratings"]]
        assert f"widoczny-komentarz-{i}" in [x["text"] for x in data["comments"]]


def test_sheets_and_self_assessments_never_appear_on_the_profile(w, db):
    match = w.m["m1"]
    db.add(Sheet(match_id=match.id, coach_id=w.u["coach"].id, status="published", difficulty="normalny",
                 published_at=utcnow(), crew_note="SEKRET-ARKUSZ", workspace_id=match.workspace_id))
    db.add(SelfAssessment(match_id=match.id, user_id=w.u["ref"].id, status="submitted", submitted_at=utcnow(),
                          good="SEKRET-SAMOOCENA", bad="SEKRET-SAMOOCENA", opinion="SEKRET-SAMOOCENA",
                          workspace_id=match.workspace_id))
    db.commit()
    w.clip("m1")
    for viewer in w.c:
        text = w.c[viewer].get(f"/referees/{w.u['ref'].id}", params={"range": "all"}, headers=JSON).text
        assert "SEKRET" not in text and "/sheets/" not in text and "/self-assessments" not in text
        assert "arkusz" not in text.lower() and "samoocen" not in text.lower()


def test_email_addresses_and_other_accounts_details_are_not_shown(w):
    for viewer in ("ref2", "coach", "admin"):
        assert "sekret.example" not in w.c[viewer].get(f"/referees/{w.u['ref'].id}", headers=JSON).text


def test_groups_are_listed_only_to_those_who_may_open_them(w):
    for viewer in ("coach", "admin"):
        assert profile(w, viewer)["groups"] == [{"id": w.g.id, "name": "Grupa Alfa"}]
    for viewer in ("coach2", "ref", "ref2"):
        assert profile(w, viewer)["groups"] == []
    assert w.c["coach2"].get(f"/groups/{w.g.id}", headers=JSON).status_code == 404  # the rule being reused


def test_a_coach_of_the_group_but_not_a_member_referee_sees_nothing_about_other_groups(w, db):
    other = groups.create_group(db, w.u["coach2"], "Grupa Beta", "")
    other.members.append(GroupMember(user_id=w.u["ref2"].id, role="referee"))
    db.commit()
    assert profile(w, "coach")["groups"] == [{"id": w.g.id, "name": "Grupa Alfa"}]
    assert [g["name"] for g in profile(w, "coach2", who="ref2")["groups"]] == ["Grupa Beta"]


# --- names ---------------------------------------------------------------------------------------------

def test_set_and_public_share_do_not_expose_the_referee_account_unless_the_set_shows_names(w, db, anon_client):
    clip = w.clip("m1")
    w.rate(clip, "coach", "correct")
    training_set = TrainingSet(name="Zestaw", description="", created_by=w.u["coach"].id)
    db.add(training_set)
    db.commit()
    set_id = training_set.id
    assert w.c["coach"].post(f"/clips/{clip.id}/sets", data={"set_id": str(set_id)}, headers=JSON).status_code == 200
    for show_names in (False, True):
        training_set.show_names = show_names
        db.commit()
        for viewer in ("coach", "ref"):
            for url in (f"/sets/{set_id}", f"/sets/{set_id}/clips/{clip.id}"):
                r = w.c[viewer].get(url, headers=JSON)
                assert r.status_code == 200, url
                assert ("Osoba ref" in r.text) is show_names, (url, show_names)
                assert "/referees/" not in r.text
    _, code = share.create_link(db, w.u["coach"], [str(clip.id)], "7")
    public = anon_client.get(f"/s/{code}", headers=JSON)
    assert public.status_code == 200 and "/referees/" not in public.text and "Osoba ref" not in public.text
