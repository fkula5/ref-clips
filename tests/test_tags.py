import io
import json
import re
import zipfile
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app import audit, config, services, share, tags
from app.models import Clip, Tag, TrainingSet, TrainingSetClip, clip_tags
from app.storage import storage
from tests.helpers import category_named, make_match, make_ready_video, mark_periods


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
    r = w.c[who].post(f"/clips/{clip.id}/update", data=data, follow_redirects=False)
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

@pytest.mark.parametrize("who", ["admin", "coach"])
def test_admin_and_coach_open_the_tab_and_change_tags(w, who):
    tag = w.tag()
    assert w.c[who].get("/admin/tags").status_code == 200
    assert w.c[who].post("/admin/tags", data={"code": "XX", "name": "Nowy"}).status_code == 200
    assert w.c[who].post(f"/admin/tags/{tag.id}/update", data={"code": "ZZ", "name": "Zmieniony"}).status_code == 200
    assert w.c[who].post(f"/admin/tags/{tag.id}/move", data={"direction": "down"}).status_code == 200
    assert w.c[who].post(f"/admin/tags/{tag.id}/delete").status_code == 200
    assert [t.code for t in tags.ordered(w.db)] == ["XX"]


@pytest.mark.parametrize("who", ["author", "crew", "outsider"])
def test_referees_get_403_everywhere_on_the_tab(w, who):
    tag = w.tag()
    assert w.c[who].get("/admin/tags").status_code == 403
    assert w.c[who].post("/admin/tags", data={"code": "XX", "name": "Nowy"}).status_code == 403
    for path in ("update", "move", "delete"):
        r = w.c[who].post(f"/admin/tags/{tag.id}/{path}", data={"code": "ZZ", "name": "Zmieniony", "direction": "down"})
        assert r.status_code == 403
    w.db.expire_all()
    assert [(t.code, t.name) for t in tags.ordered(w.db)] == [("DW", "Double whistle")]


def test_anonymous_user_is_sent_to_login(anon_client):
    assert anon_client.get("/admin/tags", follow_redirects=False).status_code in (303, 401, 403)


def test_the_tab_is_listed_for_coaches_and_admins_only(w):
    for who in ("admin", "coach"):
        assert 'href="/admin/tags"' in w.c[who].get("/admin/leagues").text
    from app import permissions
    assert permissions.admin_home_url(w.u["author"]) is None


def test_create_trims_uppercases_and_appends(w):
    r = w.c["coach"].post("/admin/tags", data={"code": " dw ", "name": "  Double   whistle ", "description": " Dwa gwizdki "})
    assert r.status_code == 200 and "Dodano tag DW — Double whistle." in r.text
    w.c["admin"].post("/admin/tags", data={"code": "HD", "name": "Help defender"})
    w.db.expire_all()
    items = tags.ordered(w.db)
    assert [(t.code, t.name, t.description, t.position) for t in items] == [
        ("DW", "Double whistle", "Dwa gwizdki", 10), ("HD", "Help defender", "", 20)]
    page = w.c["admin"].get("/admin/tags").text
    assert 'data-tag="DW"' in page and "Double whistle" in page and "<h1>Tagi</h1>" in page


@pytest.mark.parametrize("code,name,fragment", [
    ("", "Nazwa", "Podaj skrót"), ("   ", "Nazwa", "Podaj skrót"), ("D W", "Nazwa", "tylko litery"),
    ("ĄĘ", "Nazwa", "tylko litery"), ("D_W", "Nazwa", "tylko litery"), ("-DW", "Nazwa", "tylko litery"),
    ("X" * 13, "Nazwa", "najwyżej 12"), ("DW", "", "Podaj pełną nazwę"), ("DW", "x" * 101, "najwyżej 100"),
    ("dw", "Duplikat", "już istnieje"), ("Dw", "Duplikat", "już istnieje")])
def test_create_validation(w, code, name, fragment):
    w.tag("DW")
    r = w.c["admin"].post("/admin/tags", data={"code": code, "name": name})
    assert r.status_code in (409, 422) and fragment in r.text
    assert [t.code for t in tags.ordered(w.db)] == ["DW"]


def test_description_length_is_limited(w):
    r = w.c["admin"].post("/admin/tags", data={"code": "DW", "name": "N", "description": "x" * 501})
    assert r.status_code == 422 and "Opis tagu: najwyżej 500" in r.text


def test_hyphen_and_digits_are_allowed(w):
    assert tags.create(w.db, "1-on-1", "Jeden na jednego").code == "1-ON-1"


def test_rename_propagates_to_clips_and_checks_uniqueness(w):
    dw, hd = w.tag("DW"), w.tag("HD", "Help defender")
    clip = tagged(w, w.clip(), dw)
    r = w.c["coach"].post(f"/admin/tags/{dw.id}/update", data={"code": "dw2", "name": "Podwójny gwizdek", "description": "d"})
    assert r.status_code == 200 and "Zapisano tag DW2." in r.text
    w.db.expire_all()
    clip = w.db.get(Clip, clip.id)
    assert codes(clip) == ["DW2"] and clip.tags[0].name == "Podwójny gwizdek"
    page = w.c["coach"].get(f"/clips/{clip.id}").text
    assert 'title="Podwójny gwizdek">DW2</span>' in page
    r = w.c["coach"].post(f"/admin/tags/{dw.id}/update", data={"code": "hd", "name": "X"})
    assert r.status_code == 409 and "już istnieje" in r.text and 'value="hd"' in r.text
    assert w.c["coach"].post(f"/admin/tags/{hd.id}/update", data={"code": "Hd", "name": "Help"}).status_code == 200  # own code
    assert w.c["coach"].post("/admin/tags/9999/update", data={"code": "Q", "name": "Q"}).status_code == 404


def test_move_swaps_neighbours_and_stops_at_the_ends(w):
    a, b, c = w.tag("AA", "a"), w.tag("BB", "b"), w.tag("CC", "c")
    post = lambda tag, d: w.c["admin"].post(f"/admin/tags/{tag.id}/move", data={"direction": d})  # noqa: E731
    post(c, "up")
    assert [t.code for t in tags.ordered(w.db)] == ["AA", "CC", "BB"]
    post(a, "up")
    post(b, "down")
    assert [t.code for t in tags.ordered(w.db)] == ["AA", "CC", "BB"]
    assert post(a, "sideways").status_code == 422
    clip = tagged(w, w.clip(), b, a)
    assert codes(clip) == ["AA", "BB"]


def test_delete_removes_the_tag_from_clips_and_the_confirm_says_how_many(w):
    dw, hd = w.tag("DW"), w.tag("HD", "Help defender")
    c1, c2 = tagged(w, w.clip(t=1), dw, hd), tagged(w, w.clip(t=2), dw)
    dw_id, hd_id, c1_id, c2_id = dw.id, hd.id, c1.id, c2.id
    page = w.c["admin"].get("/admin/tags").text
    row = page.split('data-tag="DW"')[1].split("</tr>")[0]
    assert '<td data-label="Klipy">2</td>' in row
    assert "Zostanie zdjęty z klipów: 2." in json.loads(re.search(r"confirm\((\".*?\")\)", row)[1])
    assert "Zostanie zdjęty z klipów: 1." in json.loads(re.search(r"confirm\((\".*?\")\)", page.split('data-tag="HD"')[1])[1])
    r = w.c["admin"].post(f"/admin/tags/{dw_id}/delete")
    assert "Usunięto tag DW (zdjęty z klipów: 2)." in r.text
    w.db.expire_all()
    assert w.db.get(Tag, dw_id) is None and codes(w.db.get(Clip, c1_id)) == ["HD"] and codes(w.db.get(Clip, c2_id)) == []
    assert [t.position for t in tags.ordered(w.db)] == [10]
    assert '<td data-label="Klipy">1</td>' in w.c["admin"].get("/admin/tags").text
    assert "Usunięto tag HD (zdjęty z klipów: 1)." in w.c["admin"].post(f"/admin/tags/{hd_id}/delete").text
    assert "Brak tagów" in w.c["admin"].get("/admin/tags").text


def test_tag_routes_have_audit_labels(w):
    for key in (("POST", "/admin/tags"), ("POST", "/admin/tags/{tag_id}/update"), ("POST", "/admin/tags/{tag_id}/move"),
                ("POST", "/admin/tags/{tag_id}/delete")):
        assert key in audit.LABELS
    w.c["admin"].post("/admin/tags", data={"code": "DW", "name": "Double whistle"})
    from app.models import AuditEvent
    w.db.expire_all()
    events = list(w.db.scalars(select(AuditEvent).where(AuditEvent.action == "tag.create")))
    assert len(events) == 1 and events[0].label == "Dodanie tagu"
    tag_id = tags.ordered(w.db)[0].id
    w.c["admin"].post(f"/admin/tags/{tag_id}/delete")
    w.db.expire_all()
    event = w.db.scalar(select(AuditEvent).where(AuditEvent.action == "tag.delete"))
    assert event.target == f"tag {tag_id}" and event.label == "Usunięcie tagu"


# ---------- who may tag ----------

@pytest.mark.parametrize("who", ["author", "coach", "admin"])
def test_author_coach_and_admin_save_tags(w, who):
    dw, hd = w.tag("DW"), w.tag("HD", "Help defender")
    clip = w.clip()
    assert update(w, who, clip, dw.id, hd.id).status_code == 303
    assert codes(w.db.get(Clip, clip.id)) == ["DW", "HD"]
    assert update(w, who, clip, hd.id).status_code == 303 and codes(w.db.get(Clip, clip.id)) == ["HD"]
    assert update(w, who, clip).status_code == 303 and codes(w.db.get(Clip, clip.id)) == []


def test_a_referee_who_did_not_mark_the_clip_cannot_tag_it(w):
    dw = w.tag()
    clip = tagged(w, w.clip(author="coach"), dw)
    page = w.c["crew"].get(f"/clips/{clip.id}").text
    assert 'id="clip-edit"' in page and 'id="tag-picker"' not in page  # may describe, may not tag
    hd = w.tag("HD", "Help defender")
    r = update(w, "crew", clip, hd.id, description="Nowy opis")
    assert r.status_code == 303 and codes(w.db.get(Clip, clip.id)) == ["DW"]
    assert w.db.get(Clip, clip.id).description == "Nowy opis"  # the rest of the form still saves
    assert update(w, "outsider", clip, hd.id).status_code == 403
    assert codes(w.db.get(Clip, clip.id)) == ["DW"]


def test_the_picker_is_shown_to_those_who_may_tag(w):
    w.tag()
    clip = w.clip()
    for who in ("author", "coach", "admin"):
        page = w.c[who].get(f"/clips/{clip.id}").text
        assert 'id="tag-picker"' in page and 'name="tag_ids"' in page and 'name="tags_form"' in page
    assert 'id="tag-picker"' not in w.c["outsider"].get(f"/clips/{clip.id}").text


def test_no_picker_while_the_dictionary_is_empty(w):
    clip = w.clip()
    assert 'id="tag-picker"' not in w.c["coach"].get(f"/clips/{clip.id}").text


# ---------- form ----------

def test_unknown_and_garbage_ids_are_ignored_and_the_known_ones_saved(w):
    dw = w.tag()
    clip = w.clip()
    r = w.c["coach"].post(f"/clips/{clip.id}/update", follow_redirects=False, data={
        "official": str(clip.official_id), "category_id": str(clip.category_id), "tags_form": "1",
        "tag_ids": [str(dw.id), "99999", "abc", "", str(dw.id)]})
    assert r.status_code == 303
    w.db.expire_all()
    assert codes(w.db.get(Clip, clip.id)) == ["DW"] and w.db.scalar(select(Tag.id).where(Tag.id == 99999)) is None


def test_without_the_tags_marker_tags_stay_as_they_are(w):
    dw = w.tag()
    clip = tagged(w, w.clip(), dw)
    update(w, "coach", clip, tags_form=False, description="Inny")
    assert codes(w.db.get(Clip, clip.id)) == ["DW"] and w.db.get(Clip, clip.id).description == "Inny"


def test_a_failed_save_changes_no_tags_and_keeps_the_chips_ticked(w):
    dw, hd = w.tag(), w.tag("HD", "Help defender")
    clip = tagged(w, w.clip(), dw)
    r = update(w, "coach", clip, hd.id, category_id="")
    assert r.status_code == 422 and "Wybierz kategorię" in r.text
    chips = re.findall(r'<input type="checkbox" name="tag_ids" value="(\d+)" (checked)?', r.text)
    assert chips == [(str(dw.id), ""), (str(hd.id), "checked")]
    assert codes(w.db.get(Clip, clip.id)) == ["DW"]


def test_form_shows_current_tags_as_ticked_chips_on_the_clip_page_and_in_the_describe_queue(w):
    dw, hd = w.tag(), w.tag("HD", "Help defender")
    clip = tagged(w, w.clip(described=False), hd)
    for url in (f"/clips/{clip.id}", f"/matches/{w.match.id}/describe?clip={clip.id}"):
        page = w.c["author"].get(url).text
        chips = re.findall(r'name="tag_ids" value="(\d+)" (checked)?', page)
        assert chips == [(str(dw.id), ""), (str(hd.id), "checked")], url
        assert "Double whistle" in page and 'class="tag-choice"' in page
    r = w.c["author"].post(f"/clips/{clip.id}/update?context=describe", follow_redirects=False, data={
        "official": str(clip.official_id), "category_id": str(clip.category_id), "tags_form": "1",
        "tag_ids": [str(dw.id)]})
    w.db.expire_all()
    assert r.status_code == 303 and codes(w.db.get(Clip, clip.id)) == ["DW"] and w.db.get(Clip, clip.id).described_at


# ---------- display ----------

def test_badges_on_clip_page_list_match_and_sets(w):
    dw, hd = w.tag("DW", "Double whistle"), w.tag("HD", "Help defender")
    clip = tagged(w, w.clip(), hd, dw)
    plain = w.clip(t=7)
    badge = lambda code, name: f'<span class="tag-badge" title="{name}">{code}</span>'  # noqa: E731
    page = w.c["outsider"].get(f"/clips/{clip.id}").text
    assert badge("DW", "Double whistle") in page and badge("HD", "Help defender") in page
    assert page.index(">DW<") < page.index(">HD<")
    listing = w.c["outsider"].get("/clips").text
    row = listing.split(f'href="/clips/{clip.id}')[1].split("</tr>")[0]
    assert badge("DW", "Double whistle") in row and badge("HD", "Help defender") in row
    assert "tag-badge" not in listing.split(f'href="/clips/{plain.id}')[1].split("</tr>")[0]
    assert badge("DW", "Double whistle") in w.c["outsider"].get(f"/matches/{w.match.id}").text
    r = w.c["coach"].post("/sets", data={"name": "Akcja", "description": ""}, follow_redirects=False)
    set_id = int(r.headers["location"].rsplit("/", 1)[-1])
    w.c["coach"].post(f"/clips/{clip.id}/sets", data={"set_id": str(set_id)})
    page = w.c["outsider"].get(f"/sets/{set_id}").text
    assert badge("DW", "Double whistle") in page and badge("HD", "Help defender") in page
    player = w.c["outsider"].get(f"/sets/{set_id}/clips/{clip.id}").text
    assert badge("DW", "Double whistle") in player and badge("HD", "Help defender") in player


def test_public_share_pages_show_no_tags(w, anon_client):
    dw = w.tag("DW", "Double whistle")
    clip = tagged(w, w.clip(), dw)
    _, code = share.create_link(w.db, w.u["coach"], [str(clip.id)], "7")
    page = anon_client.get(f"/s/{code}")
    assert page.status_code == 200 and "tag-badge" not in page.text and "Double whistle" not in page.text
    assert "DW" not in page.text.replace("DWG", "")
    download = anon_client.get(f"/s/{code}/clips/1/download")
    assert download.headers["content-disposition"] == 'attachment; filename="II-liga_kroki.mp4"'
    share_page = w.c["coach"].get(f"/clips/{clip.id}").text
    assert "II-liga_kroki.mp4" in share_page  # the share panel names the public file without tags
    _, multi = share.create_link(w.db, w.u["coach"], [str(clip.id), str(w.clip(t=3).id)], "7")
    names = zipfile.ZipFile(io.BytesIO(anon_client.get(f"/s/{multi}/zip").content)).namelist()
    assert names == ["II-liga_kroki.mp4", "II-liga_kroki_2.mp4"]


# ---------- filter ----------

def ids_listed(html):
    return [int(i) for i in re.findall(r'class="btn small" href="/clips/(\d+)', html)]


def test_filter_has_all_selected_tags(w):
    dw, hd, ob = w.tag("DW"), w.tag("HD", "Help defender"), w.tag("OB", "Obstruction")
    a = tagged(w, w.clip(t=1), dw)
    b = tagged(w, w.clip(t=2), dw, hd)
    c = tagged(w, w.clip(t=3), hd, ob)
    d = w.clip(t=4)
    get = lambda *ids: sorted(ids_listed(w.c["coach"].get("/clips", params={"tag": list(ids)}).text))  # noqa: E731
    assert get() == sorted([a.id, b.id, c.id, d.id])
    assert get(dw.id) == sorted([a.id, b.id])
    assert get(hd.id) == sorted([b.id, c.id])
    assert get(dw.id, hd.id) == [b.id]
    assert get(dw.id, ob.id) == []
    assert get(dw.id, 99999) == sorted([a.id, b.id])  # a deleted tag in an old link is ignored
    assert get(0) == get() and get(-3) == get()


def test_filter_form_lists_tags_and_keeps_the_selection(w):
    dw, hd = w.tag(), w.tag("HD", "Help defender")
    page = w.c["coach"].get("/clips", params={"tag": [hd.id]}).text
    boxes = re.findall(r'<input type="checkbox" name="tag" value="(\d+)" (checked)?', page)
    assert boxes == [(str(dw.id), ""), (str(hd.id), "checked")]
    assert 'id="tag-filter"' in page
    match_page = w.c["coach"].get(f"/matches/{w.match.id}").text
    assert 'name="tag" value="%d"' % dw.id in match_page


def test_filter_hides_the_fieldset_without_tags(w):
    assert 'id="tag-filter"' not in w.c["coach"].get("/clips").text


def test_paging_keeps_the_tag_filter(w, monkeypatch):
    monkeypatch.setattr(config, "CLIP_PAGE_SIZE", 2)
    dw, hd = w.tag(), w.tag("HD", "Help defender")
    for t in range(1, 6):
        tagged(w, w.clip(t=t), dw, hd)
    for t in range(6, 9):
        tagged(w, w.clip(t=t), dw)
    first = w.c["coach"].get("/clips", params={"tag": [dw.id, hd.id]}).text
    assert len(ids_listed(first)) == 2
    links = set(re.findall(r'href="(/clips\?[^"]*page=\d+[^"]*)"', first))
    assert links and all(f"tag={dw.id}" in href and f"tag={hd.id}" in href for href in links)
    last = w.c["coach"].get("/clips", params={"tag": [dw.id, hd.id], "page": 3}).text
    assert len(ids_listed(last)) == 1
    other = w.c["coach"].get("/clips", params={"tag": [dw.id], "page": 4}).text
    assert len(ids_listed(other)) == 2
    clip_link = re.search(r'href="(/clips/\d+\?[^"]*)"', first)[1]
    assert f"tag={dw.id}" in clip_link and f"tag={hd.id}" in clip_link


def test_previous_and_next_follow_the_tag_filter(w):
    dw = w.tag()
    a, _, c = tagged(w, w.clip(t=1), dw), w.clip(t=2), tagged(w, w.clip(t=3), dw)
    page = w.c["coach"].get(f"/clips/{a.id}", params={"tag": [dw.id]}).text
    assert f'id="next-clip" rel="next" href="/clips/{c.id}?tag={dw.id}"' in page


# ---------- file names ----------

def disposition_name(response):
    assert response.status_code == 200, response.text[:200]
    return re.search(r'filename="([^"]+)"', response.headers["content-disposition"])[1]


def test_single_download_appends_the_tag_codes(w):
    dw, hd = w.tag("DW"), w.tag("1-on-1", "Jeden na jednego")
    clip = tagged(w, w.clip(), hd, dw)
    assert disposition_name(w.c["outsider"].get(f"/clips/{clip.id}/download")) == "II-liga_author_kroki_DW-1-ON-1.mp4"
    assert "II-liga_author_kroki_DW-1-ON-1.mp4" in w.c["outsider"].get(f"/clips/{clip.id}").text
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
    r = w.c["coach"].post("/sets", data={"name": "Akcja", "description": ""}, follow_redirects=False)
    set_id = int(r.headers["location"].rsplit("/", 1)[-1])
    w.c["coach"].post(f"/clips/{clip.id}/sets", data={"set_id": str(set_id)})
    name = disposition_name(w.c["outsider"].get(f"/sets/{set_id}/clips/{clip.id}/download"))
    assert name == "II-liga_CC_kroki_DW.mp4"
    assert "II-liga_CC_kroki_DW.mp4" in w.c["outsider"].get(f"/sets/{set_id}/clips/{clip.id}").text
