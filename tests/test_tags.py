import io
import re
import zipfile
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app import audit, config, services, share, tags
from app.models import Clip, Tag, TrainingSet, TrainingSetClip, clip_tags
from app.storage import storage
from tests.helpers import category_named, make_match, make_ready_video, mark_periods

JSON = {"Accept": "application/json"}
API = "/api/frontend"


@pytest.fixture()
def w(db, make_client):
    """`author` (CC) and `crew` (U1) are crew referees, `outsider` is not; the clip was marked by `author`."""
    clients, users = {}, {}
    for name, role in {"author": "referee", "crew": "referee", "outsider": "referee", "coach": "coach",
                       "admin": "admin"}.items():
        clients[name], users[name] = make_client(role, name=f"Osoba {name}")
    match = make_match(db, officials=(("CC", users["author"]), ("U1", users["crew"])), created_by=users["coach"])
    video = mark_periods(db, make_ready_video(db, match))
    world = SimpleNamespace(c=clients, u=users, db=db, match=match, video=video)

    def clip(*, t=100.0, author="author", category="kroki", described=True, file=True, official="CC"):
        row = Clip(match_id=match.id, video_id=video.id, author_id=users[author].id, time_sec=t,
                   official_id=match.official(official).id, category_id=category_named(db, category),
                   description="Opis", status="cut" if file else "new")
        if described:
            row.described_at = services.utcnow()
        db.add(row)
        db.commit()
        if file:
            row.clip_path, row.clip_version = f"clips/{row.id}_v1.mp4", 1
            with storage.open_write(row.clip_path) as fh:
                fh.write(bytes([row.id % 256]) * 64)
            db.commit()
        return row

    def tag(code="DW", name="Double whistle", description=""):
        return tags.create(db, code, name, description)

    world.clip, world.tag = clip, tag
    return world


def tagged(w, clip, *tag_list):
    clip.tags = list(tag_list)
    w.db.commit()
    w.db.refresh(clip)
    return clip


def update(w, who, clip, *tag_ids, tags_form=True, **extra):
    data = {"official": str(clip.official_id), "category_id": str(clip.category_id), "description": "Opis",
            **extra}
    if tags_form:
        data["tags_form"] = "1"
    if tag_ids:
        data["tag_ids"] = [str(i) for i in tag_ids]
    r = w.c[who].post(f"/clips/{clip.id}/update", data=data, headers=JSON)
    w.db.expire_all()
    return r


def codes(clip):
    return [t.code for t in clip.tags]


# ---------- model ----------

def test_tags_are_stored_upper_case_and_cascade_in_the_database(w):
    dw, hd = w.tag("dw"), w.tag("Hd", "Help defender")
    assert (dw.code, hd.code) == ("DW", "HD") and [t.position for t in tags.ordered(w.db)] == [10, 20]
    clip = tagged(w, w.clip(), hd, dw)
    assert codes(clip) == ["DW", "HD"]  # dictionary order, not the order they were attached in
    w.db.delete(clip)
    w.db.commit()
    assert w.db.scalar(select(clip_tags.c.tag_id).limit(1)) is None and w.db.get(Tag, dw.id) is not None
    other = tagged(w, w.clip(t=5), dw)
    w.db.execute(clip_tags.insert().values(clip_id=other.id, tag_id=hd.id))
    with pytest.raises(Exception):  # the pair is unique
        w.db.execute(clip_tags.insert().values(clip_id=other.id, tag_id=hd.id))
    w.db.rollback()


# ---------- admin tab ----------

def tab_items(w, who="admin"):
    return w.c[who].get("/admin/tags", headers=JSON).json()["items"]


@pytest.mark.parametrize("who", ["author", "crew", "outsider", "coach"])
def test_only_an_administrator_opens_and_changes_the_tab(w, who):
    tag = w.tag()
    assert w.c[who].get("/admin/tags", headers=JSON).status_code == 403
    assert w.c[who].post("/admin/tags", data={"code": "XX", "name": "Nowy"}, headers=JSON).status_code == 403
    for path in ("update", "move", "delete"):
        r = w.c[who].post(f"/admin/tags/{tag.id}/{path}", headers=JSON,
                          data={"code": "ZZ", "name": "Zmieniony", "direction": "down"})
        assert r.status_code == 403
    w.db.expire_all()
    assert [(t.code, t.name) for t in tags.ordered(w.db)] == [("DW", "Double whistle")]


def test_the_admin_home_is_only_for_admins(w):
    from app import permissions
    assert permissions.admin_home_url(w.u["author"]) is None and permissions.admin_home_url(w.u["coach"]) is None
    assert "tags" in [s["id"] for s in w.c["admin"].get("/admin", headers=JSON).json()["sections"]]
    for who in ("author", "coach"):
        assert w.c[who].get("/admin", headers=JSON).status_code == 403


def test_create_trims_uppercases_and_appends(w):
    r = w.c["admin"].post("/admin/tags", headers=JSON,
                          data={"code": " dw ", "name": "  Double   whistle ", "description": " Dwa gwizdki "})
    assert r.status_code == 200 and r.json()["notice"] == "Dodano tag DW — Double whistle."
    w.c["admin"].post("/admin/tags", data={"code": "HD", "name": "Help defender"}, headers=JSON)
    w.db.expire_all()
    items = tags.ordered(w.db)
    assert [(t.code, t.name, t.description, t.position) for t in items] == [
        ("DW", "Double whistle", "Dwa gwizdki", 10), ("HD", "Help defender", "", 20)]
    assert [(i["code"], i["name"], i["used"]) for i in tab_items(w)] == [("DW", "Double whistle", 0), ("HD", "Help defender", 0)]


@pytest.mark.parametrize("code,name,fragment", [
    ("", "Nazwa", "Podaj skrót"), ("   ", "Nazwa", "Podaj skrót"), ("D W", "Nazwa", "tylko litery"),
    ("ĄĘ", "Nazwa", "tylko litery"), ("D_W", "Nazwa", "tylko litery"), ("-DW", "Nazwa", "tylko litery"),
    ("X" * 13, "Nazwa", "najwyżej 12"), ("DW", "", "Podaj pełną nazwę"), ("DW", "x" * 101, "najwyżej 100"),
    ("dw", "Duplikat", "już istnieje"), ("Dw", "Duplikat", "już istnieje")])
def test_create_validation(w, code, name, fragment):
    w.tag("DW")
    r = w.c["admin"].post("/admin/tags", data={"code": code, "name": name}, headers=JSON)
    assert r.status_code in (409, 422) and fragment in r.json()["detail"]
    assert [t.code for t in tags.ordered(w.db)] == ["DW"]


def test_description_length_is_limited(w):
    r = w.c["admin"].post("/admin/tags", data={"code": "DW", "name": "N", "description": "x" * 501}, headers=JSON)
    assert r.status_code == 422 and "Opis tagu: najwyżej 500" in r.json()["detail"]


def test_hyphen_and_digits_are_allowed(w):
    assert tags.create(w.db, "1-on-1", "Jeden na jednego").code == "1-ON-1"


def test_rename_propagates_to_clips_and_checks_uniqueness(w):
    dw, hd = w.tag("DW"), w.tag("HD", "Help defender")
    clip = tagged(w, w.clip(), dw)
    r = w.c["admin"].post(f"/admin/tags/{dw.id}/update", headers=JSON,
                          data={"code": "dw2", "name": "Podwójny gwizdek", "description": "d"})
    assert r.status_code == 200 and r.json()["notice"] == "Zapisano tag DW2."
    w.db.expire_all()
    clip = w.db.get(Clip, clip.id)
    assert codes(clip) == ["DW2"] and clip.tags[0].name == "Podwójny gwizdek"
    shown = w.c["coach"].get(f"{API}/clips/{clip.id}").json()["tags"]
    assert shown == [{"id": dw.id, "code": "DW2", "name": "Podwójny gwizdek"}]
    r = w.c["admin"].post(f"/admin/tags/{dw.id}/update", data={"code": "hd", "name": "X"}, headers=JSON)
    assert r.status_code == 409 and "już istnieje" in r.json()["detail"]
    assert w.c["admin"].post(f"/admin/tags/{hd.id}/update", data={"code": "Hd", "name": "Help"},
                             headers=JSON).status_code == 200  # own code
    assert w.c["admin"].post("/admin/tags/9999/update", data={"code": "Q", "name": "Q"}, headers=JSON).status_code == 404


def test_move_swaps_neighbours_and_stops_at_the_ends(w):
    a, b, c = w.tag("AA", "a"), w.tag("BB", "b"), w.tag("CC", "c")
    post = lambda tag, d: w.c["admin"].post(f"/admin/tags/{tag.id}/move", data={"direction": d}, headers=JSON)  # noqa: E731
    post(c, "up")
    assert [t.code for t in tags.ordered(w.db)] == ["AA", "CC", "BB"]
    post(a, "up")
    post(b, "down")
    assert [t.code for t in tags.ordered(w.db)] == ["AA", "CC", "BB"]
    assert post(a, "sideways").status_code == 422
    clip = tagged(w, w.clip(), b, a)
    assert codes(clip) == ["AA", "BB"]


def test_delete_removes_the_tag_from_clips_and_the_tab_says_how_many(w):
    dw, hd = w.tag("DW"), w.tag("HD", "Help defender")
    c1, c2 = tagged(w, w.clip(t=1), dw, hd), tagged(w, w.clip(t=2), dw)
    dw_id, hd_id, c1_id, c2_id = dw.id, hd.id, c1.id, c2.id
    assert {i["code"]: i["used"] for i in tab_items(w)} == {"DW": 2, "HD": 1}
    r = w.c["admin"].post(f"/admin/tags/{dw_id}/delete", headers=JSON)
    assert r.json()["notice"] == "Usunięto tag DW (zdjęty z klipów: 2)."
    w.db.expire_all()
    assert w.db.get(Tag, dw_id) is None and codes(w.db.get(Clip, c1_id)) == ["HD"] and codes(w.db.get(Clip, c2_id)) == []
    assert [t.position for t in tags.ordered(w.db)] == [10]
    assert {i["code"]: i["used"] for i in tab_items(w)} == {"HD": 1}
    assert w.c["admin"].post(f"/admin/tags/{hd_id}/delete", headers=JSON).json()["notice"] == "Usunięto tag HD (zdjęty z klipów: 1)."
    assert tab_items(w) == []


def test_tag_routes_have_audit_labels(w):
    for key in (("POST", "/admin/tags"), ("POST", "/admin/tags/{tag_id}/update"), ("POST", "/admin/tags/{tag_id}/move"),
                ("POST", "/admin/tags/{tag_id}/delete")):
        assert key in audit.LABELS
    w.c["admin"].post("/admin/tags", data={"code": "DW", "name": "Double whistle"}, headers=JSON)
    from app.models import AuditEvent
    w.db.expire_all()
    events = list(w.db.scalars(select(AuditEvent).where(AuditEvent.action == "tag.create")))
    assert len(events) == 1 and events[0].label == "Dodanie tagu"
    tag_id = tags.ordered(w.db)[0].id
    w.c["admin"].post(f"/admin/tags/{tag_id}/delete", headers=JSON)
    w.db.expire_all()
    event = w.db.scalar(select(AuditEvent).where(AuditEvent.action == "tag.delete"))
    assert event.target == f"tag {tag_id}" and event.label == "Usunięcie tagu"


# ---------- who may tag ----------

def clip_json(w, who, clip, **params):
    return w.c[who].get(f"{API}/clips/{clip.id}", params=params).json()


@pytest.mark.parametrize("who", ["author", "coach", "admin"])
def test_author_coach_and_admin_save_tags(w, who):
    dw, hd = w.tag("DW"), w.tag("HD", "Help defender")
    clip = w.clip()
    assert update(w, who, clip, dw.id, hd.id).status_code == 204
    assert codes(w.db.get(Clip, clip.id)) == ["DW", "HD"]
    assert update(w, who, clip, hd.id).status_code == 204 and codes(w.db.get(Clip, clip.id)) == ["HD"]
    assert update(w, who, clip).status_code == 204 and codes(w.db.get(Clip, clip.id)) == []


def test_a_referee_who_did_not_mark_the_clip_cannot_tag_it(w):
    dw = w.tag()
    clip = tagged(w, w.clip(author="coach"), dw)
    editor = clip_json(w, "crew", clip)["editor"]
    assert editor is not None and editor["tags"] is None  # may describe, may not tag
    hd = w.tag("HD", "Help defender")
    r = update(w, "crew", clip, hd.id, description="Nowy opis")
    assert r.status_code == 204 and codes(w.db.get(Clip, clip.id)) == ["DW"]
    assert w.db.get(Clip, clip.id).description == "Nowy opis"  # the rest of the form still saves
    assert update(w, "outsider", clip, hd.id).status_code == 403
    assert codes(w.db.get(Clip, clip.id)) == ["DW"]


def test_the_tag_choices_are_offered_to_those_who_may_tag(w):
    dw = w.tag()
    clip = w.clip()
    for who in ("author", "coach", "admin"):
        editor = clip_json(w, who, clip)["editor"]
        assert [t["id"] for t in editor["tags"]] == [dw.id], who
    assert clip_json(w, "outsider", clip)["editor"] is None


def test_no_tag_choices_while_the_dictionary_is_empty(w):
    clip = w.clip()
    assert clip_json(w, "coach", clip)["editor"]["tags"] is None


# ---------- form ----------

def test_unknown_and_garbage_ids_are_ignored_and_the_known_ones_saved(w):
    dw = w.tag()
    clip = w.clip()
    r = w.c["coach"].post(f"/clips/{clip.id}/update", headers=JSON, data={
        "official": str(clip.official_id), "category_id": str(clip.category_id), "tags_form": "1",
        "tag_ids": [str(dw.id), "99999", "abc", "", str(dw.id)]})
    assert r.status_code == 204
    w.db.expire_all()
    assert codes(w.db.get(Clip, clip.id)) == ["DW"] and w.db.scalar(select(Tag.id).where(Tag.id == 99999)) is None


def test_without_the_tags_marker_tags_stay_as_they_are(w):
    dw = w.tag()
    clip = tagged(w, w.clip(), dw)
    update(w, "coach", clip, tags_form=False, description="Inny")
    assert codes(w.db.get(Clip, clip.id)) == ["DW"] and w.db.get(Clip, clip.id).description == "Inny"


def test_a_failed_save_changes_no_tags(w):
    dw, hd = w.tag(), w.tag("HD", "Help defender")
    clip = tagged(w, w.clip(), dw)
    r = update(w, "coach", clip, hd.id, category_id="")
    assert r.status_code == 422 and "Wybierz kategorię" in r.json()["detail"]
    assert codes(w.db.get(Clip, clip.id)) == ["DW"]


def test_editor_offers_the_choices_with_the_current_tags_on_the_clip_page_and_in_the_describe_queue(w):
    dw, hd = w.tag(), w.tag("HD", "Help defender")
    clip = tagged(w, w.clip(described=False), hd)
    clip_editor = clip_json(w, "author", clip)["editor"]
    describe = w.c["author"].get(f"/matches/{w.match.id}/describe", params={"clip": clip.id}, headers=JSON).json()
    for editor in (clip_editor, describe["current"]["editor"]):
        assert [t["id"] for t in editor["tags"]] == [dw.id, hd.id]
        assert [t["name"] for t in editor["tags"]] == ["Double whistle", "Help defender"]
        assert editor["values"]["tag_ids"] == [str(hd.id)]
    assert [item["id"] for item in describe["queue"]] == [clip.id]
    r = w.c["author"].post(f"/clips/{clip.id}/update", headers=JSON, data={
        "official": str(clip.official_id), "category_id": str(clip.category_id), "tags_form": "1",
        "tag_ids": [str(dw.id)]})
    w.db.expire_all()
    assert r.status_code == 204 and codes(w.db.get(Clip, clip.id)) == ["DW"] and w.db.get(Clip, clip.id).described_at


# ---------- display ----------

def test_tags_are_listed_on_clip_page_list_match_and_sets(w):
    dw, hd = w.tag("DW", "Double whistle"), w.tag("HD", "Help defender")
    clip = tagged(w, w.clip(), hd, dw)
    plain = w.clip(t=7)
    expected = [{"id": dw.id, "code": "DW", "name": "Double whistle"}, {"id": hd.id, "code": "HD", "name": "Help defender"}]
    outsider = w.c["outsider"]
    assert clip_json(w, "outsider", clip)["tags"] == expected  # dictionary order
    listing = {item["id"]: item for item in outsider.get(f"{API}/clips").json()["items"]}
    assert listing[clip.id]["tags"] == expected and listing[plain.id]["tags"] == []
    on_match = {item["id"]: item for item in outsider.get(f"{API}/matches/{w.match.id}").json()["clips"]["items"]}
    assert on_match[clip.id]["tags"] == expected
    r = w.c["coach"].post("/sets", data={"name": "Akcja", "description": ""}, headers=JSON)
    set_id = r.json()["id"]
    assert w.c["coach"].post(f"/clips/{clip.id}/sets", data={"set_id": str(set_id)}, headers=JSON).status_code == 200
    in_set = outsider.get(f"/sets/{set_id}", headers=JSON).json()["items"]
    assert [item["tags"] for item in in_set] == [expected]
    player = outsider.get(f"/sets/{set_id}/clips/{clip.id}", headers=JSON).json()
    assert player["tags"] == expected


def test_public_share_pages_show_no_tags(w, anon_client):
    dw = w.tag("DW", "Double whistle")
    clip = tagged(w, w.clip(), dw)
    _, code = share.create_link(w.db, w.u["coach"], [str(clip.id)], "7")
    page = anon_client.get(f"/s/{code}", headers=JSON)
    assert page.status_code == 200 and "tag" not in page.text.lower() and "Double whistle" not in page.text
    assert "DW" not in page.text
    assert page.json()["clips"][0]["filename"] == "II-liga_kroki.mp4"  # the public file name carries no tags
    download = anon_client.get(f"/s/{code}/clips/1/download")
    assert download.headers["content-disposition"] == 'attachment; filename="II-liga_kroki.mp4"'
    _, multi = share.create_link(w.db, w.u["coach"], [str(clip.id), str(w.clip(t=3).id)], "7")
    names = zipfile.ZipFile(io.BytesIO(anon_client.get(f"/s/{multi}/zip").content)).namelist()
    assert names == ["II-liga_kroki.mp4", "II-liga_kroki_2.mp4"]


# ---------- filter ----------

def ids_listed(response):
    return [item["id"] for item in response.json()["items"]]


def test_filter_has_all_selected_tags(w):
    dw, hd, ob = w.tag("DW"), w.tag("HD", "Help defender"), w.tag("OB", "Obstruction")
    a = tagged(w, w.clip(t=1), dw)
    b = tagged(w, w.clip(t=2), dw, hd)
    c = tagged(w, w.clip(t=3), hd, ob)
    d = w.clip(t=4)
    get = lambda *ids: sorted(ids_listed(w.c["coach"].get(f"{API}/clips", params={"tag": list(ids)})))  # noqa: E731
    assert get() == sorted([a.id, b.id, c.id, d.id])
    assert get(dw.id) == sorted([a.id, b.id])
    assert get(hd.id) == sorted([b.id, c.id])
    assert get(dw.id, hd.id) == [b.id]
    assert get(dw.id, ob.id) == []
    assert get(dw.id, 99999) == sorted([a.id, b.id])  # a deleted tag in an old link is ignored
    assert get(0) == get() and get(-3) == get()


def test_filter_lists_the_tags_and_the_match_tab_echoes_the_selection(w):
    dw, hd = w.tag(), w.tag("HD", "Help defender")
    data = w.c["coach"].get(f"{API}/clips", params={"tag": [hd.id]}).json()
    assert [t["id"] for t in data["tags"]] == [dw.id, hd.id]
    tab = w.c["coach"].get(f"{API}/matches/{w.match.id}", params={"tag": [hd.id]}).json()["clips"]
    assert [t["id"] for t in tab["tag_choices"]] == [dw.id, hd.id] and tab["tag_ids"] == [str(hd.id)]


def test_filter_has_no_choices_without_tags(w):
    assert w.c["coach"].get(f"{API}/clips").json()["tags"] == []


def test_paging_keeps_the_tag_filter(w, monkeypatch):
    monkeypatch.setattr(config, "CLIP_PAGE_SIZE", 2)
    dw, hd = w.tag(), w.tag("HD", "Help defender")
    for t in range(1, 6):
        tagged(w, w.clip(t=t), dw, hd)
    for t in range(6, 9):
        tagged(w, w.clip(t=t), dw)
    first = w.c["coach"].get(f"{API}/clips", params={"tag": [dw.id, hd.id]})
    assert len(ids_listed(first)) == 2 and (first.json()["pages"], first.json()["total"]) == (3, 5)
    last = w.c["coach"].get(f"{API}/clips", params={"tag": [dw.id, hd.id], "page": 3})
    assert len(ids_listed(last)) == 1
    other = w.c["coach"].get(f"{API}/clips", params={"tag": [dw.id], "page": 4})
    assert len(ids_listed(other)) == 2 and other.json()["pages"] == 4


def test_previous_and_next_follow_the_tag_filter(w):
    dw = w.tag()
    a, _, c = tagged(w, w.clip(t=1), dw), w.clip(t=2), tagged(w, w.clip(t=3), dw)
    assert clip_json(w, "coach", a, tag=[dw.id])["next"]["id"] == c.id
    assert clip_json(w, "coach", a)["next"]["id"] != c.id


# ---------- file names ----------

def disposition_name(response):
    assert response.status_code == 200, response.text[:200]
    return re.search(r'filename="([^"]+)"', response.headers["content-disposition"])[1]


def test_single_download_appends_the_tag_codes(w):
    dw, hd = w.tag("DW"), w.tag("1-on-1", "Jeden na jednego")
    clip = tagged(w, w.clip(), hd, dw)
    assert disposition_name(w.c["outsider"].get(f"/clips/{clip.id}/download")) == "II-liga_author_kroki_DW-1-ON-1.mp4"
    assert disposition_name(w.c["outsider"].get(f"/clips/{w.clip(t=9).id}/download")) == "II-liga_author_kroki.mp4"
    assert services.clip_filename(clip) == "II-liga_author_kroki.mp4"
    assert services.clip_filename(clip, with_referee=False, with_tags=True) == "II-liga_kroki_DW-1-ON-1.mp4"


def test_filename_with_tags_and_nothing_else(w):
    dw = w.tag()
    bare = Clip(match_id=w.match.id, video_id=w.video.id, time_sec=1, whole_team=True, tags=[dw])
    bare.match = w.match
    assert services.clip_filename(bare, with_tags=True) == "II-liga_zespol_DW.mp4"


def test_set_download_appends_the_tag_codes(w):
    dw = w.tag()
    clip = tagged(w, w.clip(), dw)
    set_id = w.c["coach"].post("/sets", data={"name": "Akcja", "description": ""}, headers=JSON).json()["id"]
    w.c["coach"].post(f"/clips/{clip.id}/sets", data={"set_id": str(set_id)}, headers=JSON)
    name = disposition_name(w.c["outsider"].get(f"/sets/{set_id}/clips/{clip.id}/download"))
    assert name == "II-liga_CC_kroki_DW.mp4"
