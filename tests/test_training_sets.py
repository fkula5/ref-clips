import re
from types import SimpleNamespace

import pytest
from sqlalchemy import func, select

from app import config, groups, services, training_sets
from app.models import (DEFAULT_WORKSPACE_ID, Clip, Comment, GroupMember, Match, Rating, TrainingGroup, TrainingSet,
                        TrainingSetClip, TrainingSetGroup)
from app.storage import storage
from tests.helpers import JSON, category_named, make_match, make_ready_video, mark_periods

SECRETS = ["Kowalski", "Filip", "Żółć", "Kasia", "SEKRET-OCENA", "SEKRET-KOMENTARZ"]


@pytest.fixture()
def w(db, make_client):
    """`coach` and `other` are coaches, `ref` a referee; the match crew is CC Filip Kowalski, U1 Kasia Żółć."""
    clients, users = {}, {}
    for name, role in {"coach": "coach", "other": "coach", "admin": "admin", "ref": "referee"}.items():
        clients[name], users[name] = make_client(role, name=f"Osoba {name}")
    match = make_match(db, created_by=users["coach"])
    video = mark_periods(db, make_ready_video(db, match))
    world = SimpleNamespace(c=clients, u=users, db=db, match=match, video=video)

    def clip(*, official="CC", category="kroki", status="cut", file=True, whole_team=False, description="Opis klipu", t=100.0):
        row = Clip(match_id=match.id, video_id=video.id, author_id=users["coach"].id, time_sec=t,
                   official_id=match.official(official).id if official else None, whole_team=whole_team,
                   category_id=category_named(db, category), description=description, status=status)
        db.add(row)
        db.commit()
        if file:
            row.clip_path, row.clip_version = f"clips/{row.id}_v1.mp4", 1
            with storage.open_write(row.clip_path) as fh:
                fh.write(b"x" * 64)
            db.commit()
        return row

    world.clip = clip
    return world


def post(w, who, url, status=200, **data):
    r = w.c[who].post(url, data=data, headers=JSON)
    assert r.status_code == status, r.text[:300]
    w.db.expire_all()
    return r


def get(w, who, url, status=200, **params):
    r = w.c[who].get(url, params=params, headers=JSON)
    assert r.status_code == status, r.text[:300]
    return r.json() if status == 200 else r


def make_set(w, who="coach", name="Akcja rzutowa", description=""):
    r = post(w, who, "/sets", name=name, description=description)
    return w.db.get(TrainingSet, r.json()["id"])


def fill(w, training_set, *clips):
    for clip in clips:
        post(w, "coach", f"/clips/{clip.id}/sets", set_id=str(training_set.id))
    w.db.expire_all()


def order(w, training_set):
    w.db.expire_all()
    return [i.clip_id for i in training_sets.items_of(w.db, training_set)]


def test_everyone_views_but_only_coaches_and_admins_mutate(w):
    training_set = make_set(w)
    clip = w.clip()
    fill(w, training_set, clip)
    group = groups.create_group(w.db, w.u["coach"], "Grupa A", "")
    mutations = [
        ("/sets", {"name": "x"}), ("/sets/{s}/edit", {"name": "x"}), ("/sets/{s}/delete", {}),
        ("/sets/{s}/clips/{c}/note", {"note": "x"}), ("/sets/{s}/clips/{c}/move", {"direction": "down"}),
        ("/sets/{s}/clips/{c}/remove", {}), ("/sets/{s}/groups", {"group_id": str(group.id)}),
        ("/sets/{s}/groups/{g}/unpin", {}), ("/clips/{c}/sets", {"set_id": "{s}"}),
    ]
    for url, data in mutations:
        url = url.format(s=training_set.id, c=clip.id, g=group.id)
        data = {k: v.format(s=training_set.id) for k, v in data.items()}
        r = w.c["ref"].post(url, data=data, headers=JSON)
        assert r.status_code == 403, url
    w.db.expire_all()
    assert (training_set.name, len(training_set.items), len(training_set.pins)) == ("Akcja rzutowa", 1, 0)

    as_ref = get(w, "ref", f"/sets/{training_set.id}")
    assert as_ref["can_edit"] is False and as_ref["group_choices"] == []
    assert [item["id"] for item in as_ref["items"]] == [clip.id]
    assert get(w, "coach", f"/sets/{training_set.id}")["group_choices"] == [{"value": str(group.id), "label": "Grupa A"}]
    assert get(w, "ref", f"/sets/{training_set.id}/clips/{clip.id}")["can_edit"] is False
    assert get(w, "coach", f"/sets/{training_set.id}/clips/{clip.id}")["can_edit"] is True
    assert get(w, "ref", "/sets")["can_edit"] is False and get(w, "coach", "/sets")["can_edit"] is True
    assert get(w, "ref", f"/api/frontend/clips/{clip.id}")["set_choices"] is None
    assert [c["id"] for c in get(w, "other", f"/api/frontend/clips/{clip.id}")["set_choices"]] == [training_set.id]
    make_set(w, "admin", name="Od admina")
    make_set(w, "other", name="Od innego")


def test_any_coach_edits_any_set_and_csrf_is_required(w):
    training_set = make_set(w, "coach")
    post(w, "other", f"/sets/{training_set.id}/edit", name="Zmieniony", description="Nowy opis", show_names="1")
    assert (training_set.name, training_set.description, training_set.show_names) == ("Zmieniony", "Nowy opis", True)
    post(w, "admin", f"/sets/{training_set.id}/delete")
    assert w.db.scalar(select(func.count()).select_from(TrainingSet)) == 0
    r = w.c["coach"].post("/sets", data={"name": "Bez tokenu"}, headers={**JSON, "X-CSRF-Token": "zly"})
    assert r.status_code == 403 and w.db.scalar(select(func.count()).select_from(TrainingSet)) == 0


def test_set_form_errors_are_reported_and_nothing_is_saved(w):
    for data, message in [({"name": "  ", "description": "wpisany opis"}, "Podaj nazwę zestawu"),
                          ({"name": "n" * 101}, "najwyżej 100 znaków"),
                          ({"name": "ok", "description": "d" * 1001}, "najwyżej 1000 znaków")]:
        r = w.c["coach"].post("/sets", data=data, headers=JSON)
        assert r.status_code == 422 and message in r.json()["detail"], data
    training_set = make_set(w)
    r = w.c["coach"].post(f"/sets/{training_set.id}/edit", data={"name": "", "description": "inny opis"}, headers=JSON)
    assert r.status_code == 422 and "Podaj nazwę zestawu" in r.json()["detail"]
    assert w.db.scalar(select(func.count()).select_from(TrainingSet)) == 1
    w.db.expire_all()
    assert (training_set.name, training_set.description) == ("Akcja rzutowa", "")


def test_user_text_is_returned_verbatim_for_the_client_to_escape(w):
    training_set = make_set(w, name="<b>Zestaw</b>", description="<script>alert(1)</script>")
    clip = w.clip(description="<i>opis</i>")
    fill(w, training_set, clip)
    post(w, "coach", f"/sets/{training_set.id}/clips/{clip.id}/note", note="<img src=x onerror=alert(2)>")
    listed = get(w, "ref", "/sets")["items"][0]
    assert (listed["name"], listed["description"]) == ("<b>Zestaw</b>", "<script>alert(1)</script>")
    item = get(w, "ref", f"/sets/{training_set.id}/clips/{clip.id}")
    assert (item["note"], item["description"]) == ("<img src=x onerror=alert(2)>", "<i>opis</i>")


def test_only_cut_clips_with_a_file_are_added_and_only_once(w):
    training_set = make_set(w)
    ready = w.clip()
    for bad in (w.clip(status="new", file=False), w.clip(status="queued", file=False), w.clip(status="error", file=False),
                w.clip(status="cut", file=False)):
        r = w.c["coach"].post(f"/clips/{bad.id}/sets", data={"set_id": str(training_set.id)}, headers=JSON)
        assert r.status_code == 409 and "tylko wycięty klip" in r.json()["detail"]
        r = w.c["coach"].post(f"/clips/{bad.id}/sets", data={"new_name": "Nowy"}, headers=JSON)
        assert r.status_code == 409
    assert w.db.scalar(select(func.count()).select_from(TrainingSet)) == 1  # the "new set" was not created either
    assert w.db.scalar(select(func.count()).select_from(TrainingSetClip)) == 0
    r = post(w, "coach", f"/clips/{ready.id}/sets", set_id=str(training_set.id))
    assert r.json() == {"id": training_set.id}
    r = w.c["other"].post(f"/clips/{ready.id}/sets", data={"set_id": str(training_set.id)}, headers=JSON)
    assert r.status_code == 409 and "jest już w zestawie" in r.json()["detail"]
    assert w.db.scalar(select(func.count()).select_from(TrainingSetClip)) == 1
    choices = get(w, "coach", f"/api/frontend/clips/{ready.id}")["set_choices"]
    assert choices == [{"id": training_set.id, "name": "Akcja rzutowa", "has_clip": True}]


def test_add_to_a_new_or_existing_set_from_the_clip_page(w):
    clip = w.clip()
    r = post(w, "coach", f"/clips/{clip.id}/sets", new_name="  Blok / szarża ")
    created = w.db.scalar(select(TrainingSet).where(TrainingSet.name == "Blok / szarża"))
    assert r.json() == {"id": created.id}
    assert created.created_by == w.u["coach"].id and [i.clip_id for i in created.items] == [clip.id]
    for data, message in [({}, "Wybierz zestaw z listy"), ({"set_id": "999"}, "Wybierz zestaw z listy"),
                          ({"set_id": "abc"}, "Wybierz zestaw z listy"),
                          ({"set_id": str(created.id), "new_name": "Drugi"}, "nie oba naraz"),
                          ({"new_name": "n" * 101}, "najwyżej 100 znaków")]:
        r = w.c["coach"].post(f"/clips/{w.clip().id}/sets", data=data, headers=JSON)
        assert r.status_code == 422 and message in r.json()["detail"], data
    assert w.db.scalar(select(func.count()).select_from(TrainingSet)) == 1
    other_clip = w.clip(t=200)
    r = w.c["coach"].post(f"/clips/{other_clip.id}/sets", data={"set_id": "", "new_name": "n" * 101}, headers=JSON)
    assert r.status_code == 422 and "Nazwa zestawu" in r.json()["detail"]
    post(w, "coach", f"/clips/{other_clip.id}/sets", set_id=str(created.id))
    assert [i.clip_id for i in training_sets.items_of(w.db, created)] == [clip.id, other_clip.id]


def test_order_can_be_changed_and_clips_removed(w):
    training_set = make_set(w)
    a, b, c = w.clip(t=10), w.clip(t=20), w.clip(t=30)
    fill(w, training_set, a, b, c)
    assert order(w, training_set) == [a.id, b.id, c.id]
    move = lambda who, clip, direction: post(w, who, f"/sets/{training_set.id}/clips/{clip.id}/move", direction=direction)  # noqa: E731
    move("coach", c, "up")
    assert order(w, training_set) == [a.id, c.id, b.id]
    move("other", a, "down")
    assert order(w, training_set) == [c.id, a.id, b.id]
    move("admin", c, "up")  # already first
    move("admin", b, "down")  # already last
    assert order(w, training_set) == [c.id, a.id, b.id]
    assert [i.position for i in training_sets.items_of(w.db, training_set)] == [1, 2, 3]
    assert w.c["coach"].post(f"/sets/{training_set.id}/clips/{a.id}/move", data={"direction": "sideways"},
                             headers=JSON).status_code == 422
    post(w, "coach", f"/sets/{training_set.id}/clips/{a.id}/remove")
    assert order(w, training_set) == [c.id, b.id]
    assert [i.position for i in training_sets.items_of(w.db, training_set)] == [1, 2]
    assert w.db.get(Clip, a.id) is not None  # only the membership goes
    assert w.c["coach"].post(f"/sets/{training_set.id}/clips/{a.id}/remove", headers=JSON).status_code == 404
    assert w.c["coach"].post(f"/sets/{training_set.id}/clips/{a.id}/move", data={"direction": "up"},
                             headers=JSON).status_code == 404
    assert [item["id"] for item in get(w, "coach", f"/sets/{training_set.id}")["items"]] == [c.id, b.id]
    new = w.clip(t=40)
    fill(w, training_set, new)
    assert order(w, training_set) == [c.id, b.id, new.id]


def test_viewer_shows_position_and_neighbours(w):
    training_set = make_set(w)
    a, b, c = w.clip(t=10), w.clip(t=20), w.clip(t=30)
    fill(w, training_set, a, b, c)
    base = f"/sets/{training_set.id}/clips/"
    first, middle, last = (get(w, "ref", base + str(x.id)) for x in (a, b, c))
    assert [(x["index"], x["total"]) for x in (first, middle, last)] == [(1, 3), (2, 3), (3, 3)]
    assert (first["previous"], first["next"]) == (None, b.id)
    assert (middle["previous"], middle["next"]) == (a.id, c.id)
    assert (last["previous"], last["next"]) == (b.id, None)
    assert middle["stream"] == f"/clips/{b.id}/file?v=1" and middle["id"] == b.id
    assert get(w, "ref", f"/sets/{training_set.id}/clips/{w.clip().id}", status=404)  # not in this set
    assert get(w, "ref", f"/sets/999/clips/{a.id}", status=404)
    assert [item["id"] for item in get(w, "ref", f"/sets/{training_set.id}")["items"]] == [a.id, b.id, c.id]


def test_notes_are_the_coachs_own_and_never_change_the_description(w):
    training_set = make_set(w)
    clip = w.clip(description="Oryginalny opis")
    fill(w, training_set, clip)
    url = f"/sets/{training_set.id}/clips/{clip.id}"
    post(w, "other", url + "/note", note="  Patrz na pozycję CC.\r\nDruga linia  ")
    w.db.expire_all()
    assert w.db.get(TrainingSetClip, (training_set.id, clip.id)).note == "Patrz na pozycję CC.\nDruga linia"
    assert w.db.get(Clip, clip.id).description == "Oryginalny opis"
    for who in ("ref", "coach"):
        shown = get(w, who, url)
        assert shown["note"] == "Patrz na pozycję CC.\nDruga linia" and shown["description"] == "Oryginalny opis"
    post(w, "coach", url + "/note", note="")
    assert get(w, "ref", url)["note"] == ""
    r = w.c["coach"].post(url + "/note", data={"note": "z" * (config.TEXT_MAX_CHARS + 1)}, headers=JSON)
    assert r.status_code == 422 and "najwyżej" in r.json()["detail"]
    assert w.db.get(TrainingSetClip, (training_set.id, clip.id)).note == ""
    other_clip = w.clip()
    assert w.c["coach"].post(f"/sets/{training_set.id}/clips/{other_clip.id}/note", data={"note": "x"},
                             headers=JSON).status_code == 404
    assert w.db.get(Clip, clip.id).description == "Oryginalny opis"


def test_names_are_hidden_until_the_set_shows_them(w):
    training_set = make_set(w)
    cc, u1, team, nobody = w.clip(official="CC"), w.clip(official="U1"), w.clip(whole_team=True, official=None), w.clip(official=None)
    fill(w, training_set, cc, u1, team, nobody)
    w.db.add(Rating(clip_id=cc.id, coach_id=w.u["coach"].id, verdict="correct", comment="SEKRET-OCENA",
                    workspace_id=DEFAULT_WORKSPACE_ID))
    w.db.add(Comment(clip_id=cc.id, author_id=w.u["coach"].id, body="SEKRET-KOMENTARZ",
                     workspace_id=DEFAULT_WORKSPACE_ID))
    w.db.commit()
    overview = f"/sets/{training_set.id}"
    urls = [overview] + [f"{overview}/clips/{c.id}" for c in (cc, u1, team, nobody)]
    for who in ("ref", "coach", "admin"):
        for url in urls:
            r = w.c[who].get(url, headers=JSON)
            assert r.status_code == 200 and not any(secret in r.text for secret in SECRETS), (who, url)
        assert get(w, who, urls[0])["show_names"] is False
        assert [get(w, who, url)["official"] for url in urls[1:]] == ["CC", "U1", "cały zespół", ""]
        assert {item["official"] for item in get(w, who, urls[0])["items"]} == {"CC", "U1", "cały zespół", ""}
        shown = get(w, who, urls[1])
        assert shown["match"] == "28.10.2026 · Legia – Wisła" and shown["level"] == "II liga"
    assert get(w, "coach", urls[0])["show_names"] is False
    post(w, "other", f"/sets/{training_set.id}/edit", name="Akcja rzutowa", description="", show_names="1")
    for who in ("ref", "coach"):
        shown = get(w, who, urls[0])
        assert shown["show_names"] is True
        assert {item["official"] for item in shown["items"]} == {"CC · Filip Kowalski", "U1 · Kasia Żółć", "cały zespół", ""}
        assert get(w, who, urls[1])["official"] == "CC · Filip Kowalski"
    assert "SEKRET" not in w.c["ref"].get(urls[1], headers=JSON).text  # ratings and comments stay on the clip page
    clip_page = get(w, "ref", f"/api/frontend/clips/{cc.id}")
    assert "SEKRET-OCENA" in str(clip_page["ratings"]) and "SEKRET-KOMENTARZ" in str(clip_page["comments"])
    post(w, "coach", f"/sets/{training_set.id}/edit", name="Akcja rzutowa", description="")  # unchecked = hidden again
    assert "Kowalski" not in w.c["ref"].get(urls[1], headers=JSON).text


def test_download_filename_follows_the_names_setting(w):
    training_set = make_set(w)
    cc, team = w.clip(official="CC"), w.clip(whole_team=True, official=None, category="aut")
    fill(w, training_set, cc, team)
    base = f"/sets/{training_set.id}/clips/"

    def name(who, clip):
        r = w.c[who].get(f"{base}{clip.id}/download")
        assert r.status_code == 200 and r.content == b"x" * 64
        return re.search(r'filename="([^"]+)"', r.headers["content-disposition"])[1]

    for who in ("ref", "coach"):
        assert name(who, cc) == "II-liga_CC_kroki.mp4" and name(who, team) == "II-liga_zespol_aut.mp4"
    post(w, "coach", f"/sets/{training_set.id}/edit", name="Akcja rzutowa", description="", show_names="1")
    assert name("ref", cc) == "II-liga_Kowalski_kroki.mp4" and name("ref", team) == "II-liga_zespol_aut.mp4"
    assert w.c["ref"].get(f"/clips/{cc.id}/download").headers["content-disposition"].endswith('II-liga_Kowalski_kroki.mp4"')
    assert w.c["ref"].get(f"{base}{w.clip().id}/download").status_code == 404
    post(w, "coach", f"/sets/{training_set.id}/edit", name="Akcja rzutowa", description="")
    assert w.c["ref"].get(f"/clips/{cc.id}/download").headers["content-disposition"].endswith('II-liga_Kowalski_kroki.mp4"')  # unchanged elsewhere


def test_clip_filename_variants(w):
    clip = w.clip(official="U1")
    assert services.clip_filename(clip) == "II-liga_Zolc_kroki.mp4"
    assert services.clip_filename(clip, function_only=True) == "II-liga_U1_kroki.mp4"
    assert services.clip_filename(clip, with_referee=False, function_only=True) == "II-liga_kroki.mp4"


def test_deleted_clips_and_matches_leave_the_set_but_the_set_stays(w):
    training_set = make_set(w)
    kept = w.clip(t=10)
    doomed = w.clip(t=20)
    other = make_match(w.db)
    video = make_ready_video(w.db, other)
    other_match_clip = Clip(match_id=other.id, video_id=video.id, time_sec=5, status="cut", clip_path="clips/om.mp4")
    w.db.add(other_match_clip)
    w.db.commit()
    with storage.open_write(other_match_clip.clip_path) as fh:
        fh.write(b"x")
    fill(w, training_set, kept, doomed, other_match_clip)
    assert order(w, training_set) == [kept.id, doomed.id, other_match_clip.id]
    post(w, "admin", f"/clips/{doomed.id}/delete", status=204)
    assert order(w, training_set) == [kept.id, other_match_clip.id]
    w.db.delete(w.db.get(Match, other.id))
    w.db.commit()
    assert order(w, training_set) == [kept.id]
    overview = get(w, "ref", f"/sets/{training_set.id}")
    assert get(w, "ref", f"/sets/{training_set.id}/clips/{kept.id}")["id"] == kept.id
    assert [item["id"] for item in overview["items"]] == [kept.id]
    w.db.delete(w.db.get(Match, w.match.id))
    w.db.commit()
    assert order(w, training_set) == [] and w.db.get(TrainingSet, training_set.id) is not None
    assert get(w, "coach", f"/sets/{training_set.id}")["items"] == []


def test_deleting_a_set_keeps_clips_and_groups(w):
    training_set = make_set(w)
    clip = w.clip()
    fill(w, training_set, clip)
    group = groups.create_group(w.db, w.u["coach"], "Grupa A", "")
    post(w, "coach", f"/sets/{training_set.id}/groups", group_id=str(group.id))
    set_id = training_set.id
    post(w, "coach", f"/sets/{set_id}/delete")
    w.db.expire_all()
    assert w.db.get(Clip, clip.id) and w.db.get(TrainingGroup, group.id)
    assert w.db.scalar(select(func.count()).select_from(TrainingSetClip)) == 0
    assert w.db.scalar(select(func.count()).select_from(TrainingSetGroup)) == 0
    assert get(w, "coach", f"/sets/{set_id}", status=404)
    assert get(w, "coach", "/sets")["items"] == []


def test_pinning_a_set_shows_it_in_the_group_view(w):
    training_set = make_set(w)
    plain = make_set(w, name="Bez grupy")
    fill(w, training_set, w.clip(), w.clip(t=2))
    group = groups.create_group(w.db, w.u["coach"], "Grupa A", "")
    empty = groups.create_group(w.db, w.u["coach"], "Pusta", "")
    group.members.append(GroupMember(user_id=w.u["ref"].id, role="referee"))
    w.db.commit()
    assert get(w, "coach", f"/groups/{group.id}")["pinned"] == []
    post(w, "other", f"/sets/{training_set.id}/groups", group_id=str(group.id))
    pinned = [{"id": training_set.id, "name": "Akcja rzutowa", "clips": 2}]
    assert get(w, "coach", f"/groups/{group.id}")["pinned"] == pinned
    assert get(w, "admin", f"/groups/{empty.id}")["pinned"] == []
    assert get(w, "admin", f"/groups/{group.id}")["pinned"] == pinned
    for who in ("ref", "coach"):  # the referee only sees the list of their groups
        listed = {item["name"]: item["pinned"] for item in get(w, who, "/groups")["items"]}
        assert listed["Grupa A"] == pinned
    assert [pin["name"] for pin in get(w, "ref", f"/sets/{training_set.id}")["groups"]] == ["Grupa A"]
    r = w.c["coach"].post(f"/sets/{training_set.id}/groups", data={"group_id": str(group.id)}, headers=JSON)
    assert r.status_code == 409 and "już przypięty" in r.json()["detail"]
    post(w, "coach", f"/sets/{plain.id}/groups", group_id=str(group.id))
    post(w, "coach", f"/sets/{plain.id}/groups", group_id=str(empty.id))
    assert {p.group_id for p in plain.pins} == {group.id, empty.id}
    for bad in ("", "999", "x"):
        assert w.c["coach"].post(f"/sets/{plain.id}/groups", data={"group_id": bad}, headers=JSON).status_code == 422
    post(w, "admin", f"/sets/{training_set.id}/groups/{group.id}/unpin")
    assert [p["name"] for p in get(w, "coach", f"/groups/{group.id}")["pinned"]] == ["Bez grupy"]
    assert w.c["coach"].post(f"/sets/{training_set.id}/groups/{group.id}/unpin", headers=JSON).status_code == 404
    w.db.delete(w.db.get(TrainingGroup, group.id))
    w.db.commit()
    w.db.expire_all()
    assert w.db.get(TrainingSet, plain.id) and [p.group_id for p in w.db.get(TrainingSet, plain.id).pins] == [empty.id]


def test_set_list_is_paginated_with_clip_counts(w, monkeypatch):
    monkeypatch.setattr(config, "SET_PAGE_SIZE", 2)
    sets = [make_set(w, name=f"Zestaw {n}") for n in range(1, 6)]
    fill(w, sets[0], w.clip(), w.clip(t=2), w.clip(t=3))

    def listed(**params):
        data = get(w, "ref", "/sets", **params)
        return [(row["name"], row["clips"]) for row in data["items"]], data

    rows, data = listed()
    assert rows == [("Zestaw 1", 3), ("Zestaw 2", 0)] and (data["page"], data["pages"]) == (1, 3)
    assert listed(page=2)[0] == [("Zestaw 3", 0), ("Zestaw 4", 0)]
    rows, data = listed(page=3)
    assert rows == [("Zestaw 5", 0)] and (data["page"], data["pages"]) == (3, 3)
    assert listed(page=99)[0] == rows and listed(page="abc")[0][0][0] == "Zestaw 1"


def test_empty_list_and_unknown_set(w):
    for who, can_edit in (("ref", False), ("coach", True)):
        data = get(w, who, "/sets")
        assert data["items"] == [] and data["can_edit"] is can_edit
        assert get(w, who, "/sets/999", status=404)
