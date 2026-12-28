"""JSON side of clip tags for the Vue app: the dictionary tab, badges, the tag chips of the clip form and the filter."""
import pytest

from app import tags
from tests.helpers import make_standalone_clip
from tests.test_tags import w, tagged  # noqa: F401 (fixture)

JSON = {"Accept": "application/json"}
BASE = "/api/frontend"


def codes(clip):
    return [t.code for t in clip.tags]


@pytest.mark.parametrize("who", ["admin", "coach"])
def test_dictionary_tab_lists_and_changes_tags_as_json(w, who):
    client = w.c[who]
    first = w.tag("DW", "Double whistle", "Dwa gwizdki")
    listing = client.get("/admin/tags", headers=JSON)
    assert listing.status_code == 200 and listing.headers["Cache-Control"] == "no-store"
    assert listing.json() == {
        "items": [{"id": first.id, "code": "DW", "name": "Double whistle", "description": "Dwa gwizdki", "used": 0,
                   "used_elsewhere": False}],
        "limits": {"code": tags.CODE_MAX, "name": tags.NAME_MAX, "description": tags.DESCRIPTION_MAX}}

    created = client.post("/admin/tags", data={"code": "hd", "name": "Help defender"}, headers=JSON)
    assert created.status_code == 200 and created.json() == {"notice": "Dodano tag HD — Help defender.", "target": "/admin/tags"}
    w.db.expire_all()
    hd = next(t for t in tags.ordered(w.db) if t.code == "HD")

    saved = client.post(f"/admin/tags/{hd.id}/update", data={"code": "HX", "name": "Help", "description": "x"}, headers=JSON)
    assert saved.json()["notice"] == "Zapisano tag HX."
    assert client.post(f"/admin/tags/{hd.id}/move", data={"direction": "up"}, headers=JSON).status_code == 200
    w.db.expire_all()
    assert [t.code for t in tags.ordered(w.db)] == ["HX", "DW"]

    tagged(w, w.clip(), first)
    gone = client.post(f"/admin/tags/{first.id}/delete", headers=JSON)
    assert gone.json()["notice"] == "Usunięto tag DW (zdjęty z klipów: 1)."
    assert [t["code"] for t in client.get("/admin/tags", headers=JSON).json()["items"]] == ["HX"]


def test_dictionary_errors_are_json_with_the_classic_status(w):
    client = w.c["admin"]
    tag = w.tag()
    for data, status in (({"code": "", "name": "x"}, 422), ({"code": "dw", "name": "Inny"}, 409),
                         ({"code": "ĄĆ", "name": "x"}, 422), ({"code": "A", "name": ""}, 422)):
        response = client.post("/admin/tags", data=data, headers=JSON)
        assert response.status_code == status and isinstance(response.json()["detail"], str)
    response = client.post(f"/admin/tags/{tag.id}/move", data={"direction": "sideways"}, headers=JSON)
    assert response.status_code == 422
    assert client.post("/admin/tags/9999/delete", headers=JSON).status_code == 404
    assert [t.code for t in tags.ordered(w.db)] == ["DW"]


@pytest.mark.parametrize("who", ["author", "outsider"])
def test_referees_cannot_reach_the_dictionary_json(w, who):
    tag = w.tag()
    client = w.c[who]
    assert client.get("/admin/tags", headers=JSON).status_code == 403
    assert client.post("/admin/tags", data={"code": "XX", "name": "Nowy"}, headers=JSON).status_code == 403
    assert client.post(f"/admin/tags/{tag.id}/delete", headers=JSON).status_code == 403
    assert [t.code for t in tags.ordered(w.db)] == ["DW"]


def test_dictionary_json_needs_a_session_and_a_csrf_token(w, anon_client):
    assert anon_client.get("/admin/tags", headers=JSON).status_code == 401
    client = w.c["admin"]
    token = client.headers.pop("X-CSRF-Token")
    assert client.post("/admin/tags", data={"code": "XX", "name": "Nowy"}, headers=JSON).status_code == 403
    client.headers["X-CSRF-Token"] = token
    assert tags.ordered(w.db) == []


def test_admin_home_lists_the_tags_section_for_coaches_and_admins(w):
    for who in ("admin", "coach"):
        sections = [s["id"] for s in w.c[who].get("/admin", headers=JSON).json()["sections"]]
        assert "tags" in sections


def test_clip_detail_carries_badges_and_the_tag_chips_only_for_those_who_may_tag(w):
    dw, hd = w.tag("DW", "Double whistle", "Dwa gwizdki"), w.tag("HD", "Help defender")
    clip = tagged(w, w.clip(), hd, dw)
    expected = [{"id": dw.id, "code": "DW", "name": "Double whistle"}, {"id": hd.id, "code": "HD", "name": "Help defender"}]

    seen = {}
    for who in ("author", "crew", "outsider", "coach", "admin"):
        data = w.c[who].get(f"{BASE}/clips/{clip.id}").json()
        assert data["tags"] == expected  # everybody who may see the clip sees its tags
        seen[who] = data["editor"]
    assert seen["outsider"] is None  # not a describer at all
    assert seen["crew"]["tags"] is None  # may describe, may not tag: no chips and no marker
    for who in ("author", "coach", "admin"):
        assert [c["code"] for c in seen[who]["tags"]] == ["DW", "HD"]
        assert seen[who]["tags"][0]["description"] == "Dwa gwizdki"
        assert seen[who]["values"]["tag_ids"] == [str(dw.id), str(hd.id)]


def test_an_empty_dictionary_shows_no_chips(w):
    clip = w.clip()
    assert w.c["coach"].get(f"{BASE}/clips/{clip.id}").json()["editor"]["tags"] is None


def test_tags_are_saved_with_the_description_json_form(w):
    dw, hd = w.tag("DW", "Double whistle"), w.tag("HD", "Help defender")
    clip = w.clip()
    fields = {"official": str(clip.official_id), "category_id": str(clip.category_id), "description": "Nowy opis"}
    ok = w.c["coach"].post(f"/clips/{clip.id}/update", data={**fields, "tags_form": "1", "tag_ids": [str(dw.id), str(hd.id)]},
                           headers=JSON)
    assert ok.status_code == 204
    w.db.expire_all()
    assert codes(clip) == ["DW", "HD"]
    # without the marker the tags stay, with it and no ids they are cleared
    assert w.c["coach"].post(f"/clips/{clip.id}/update", data=fields, headers=JSON).status_code == 204
    w.db.expire_all()
    assert codes(clip) == ["DW", "HD"]
    # a referee of the crew who did not mark the clip describes it but cannot change the tags
    assert w.c["crew"].post(f"/clips/{clip.id}/update", data={**fields, "tags_form": "1"}, headers=JSON).status_code == 204
    w.db.expire_all()
    assert codes(clip) == ["DW", "HD"]
    assert w.c["author"].post(f"/clips/{clip.id}/update", data={**fields, "tags_form": "1"}, headers=JSON).status_code == 204
    w.db.expire_all()
    assert codes(clip) == []


def test_describe_queue_json_has_the_tag_editor(w):
    w.tag()
    clip = w.clip(described=False)
    data = w.c["coach"].get(f"/matches/{w.match.id}/describe?clip={clip.id}", headers=JSON).json()
    assert [c["code"] for c in data["current"]["editor"]["tags"]] == ["DW"]
    assert data["current"]["editor"]["standalone"] is False and data["current"]["editor"]["header"] is None


def test_library_filters_by_all_chosen_tags_and_lists_badges(w):
    dw, hd = w.tag("DW", "Double whistle"), w.tag("HD", "Help defender")
    both = tagged(w, w.clip(t=10), dw, hd)
    only_dw = tagged(w, w.clip(t=20), dw)
    plain = w.clip(t=30)
    client = w.c["coach"]

    def ids(query):
        data = client.get(f"{BASE}/clips?{query}").json()
        return sorted(item["id"] for item in data["items"])

    assert ids("") == sorted([both.id, only_dw.id, plain.id])
    assert ids(f"tag={dw.id}") == sorted([both.id, only_dw.id])
    assert ids(f"tag={dw.id}&tag={hd.id}") == [both.id]
    assert ids(f"tag={dw.id}&tag={hd.id}&tag=99999") == [both.id]  # a deleted tag is ignored
    assert ids("tag=abc") == sorted([both.id, only_dw.id, plain.id])
    data = client.get(f"{BASE}/clips").json()
    assert [t["code"] for t in data["tags"]] == ["DW", "HD"]
    item = next(item for item in data["items"] if item["id"] == both.id)
    assert [t["code"] for t in item["tags"]] == ["DW", "HD"]


def test_library_source_filter_and_marker_for_clips_without_a_match(w):
    own = make_standalone_clip(w.db, w.u["author"])
    regular = w.clip()
    client = w.c["coach"]
    everything = client.get(f"{BASE}/clips").json()
    assert {"value": "standalone", "label": "bez meczu"} in everything["options"]["source"]
    assert {item["id"]: item["standalone"] for item in everything["items"]} == {own.id: True, regular.id: False}
    assert [i["id"] for i in client.get(f"{BASE}/clips?source=standalone").json()["items"]] == [own.id]
    assert [i["id"] for i in client.get(f"{BASE}/clips?source=match").json()["items"]] == [regular.id]
    # carriers are not matches: they do not appear in the match filter
    assert all(opt["label"] != own.match.title for opt in everything["options"]["match_id"])


def test_match_tab_filters_clips_by_tag(w):
    dw, hd = w.tag("DW", "Double whistle"), w.tag("HD", "Help defender")
    first = tagged(w, w.clip(t=10), dw, hd)
    second = tagged(w, w.clip(t=20), dw)
    client = w.c["coach"]
    data = client.get(f"{BASE}/matches/{w.match.id}").json()["clips"]
    assert data["total"] == 2 and data["tag_ids"] == []
    assert [t["code"] for t in data["tag_choices"]] == ["DW", "HD"]
    filtered = client.get(f"{BASE}/matches/{w.match.id}?tag={dw.id}&tag={hd.id}").json()["clips"]
    assert [c["id"] for c in filtered["items"]] == [first.id] and filtered["tag_ids"] == [str(dw.id), str(hd.id)]
    assert [c["id"] for c in client.get(f"{BASE}/matches/{w.match.id}?tag={dw.id}").json()["clips"]["items"]] == [first.id, second.id]
    assert [t["code"] for t in filtered["items"][0]["tags"]] == ["DW", "HD"]


def test_training_set_items_carry_tags(w):
    from app import training_sets
    dw = w.tag()
    clip = tagged(w, w.clip(), dw)
    training_set = training_sets.create_set(w.db, w.u["coach"], "Zestaw", "")
    training_sets.add_clip_to(w.db, w.u["coach"], clip, str(training_set.id), "")
    w.db.commit()
    detail = w.c["coach"].get(f"/sets/{training_set.id}", headers=JSON).json()
    assert detail["items"][0]["tags"] == [{"id": dw.id, "code": "DW", "name": "Double whistle"}]
    single = w.c["coach"].get(f"/sets/{training_set.id}/clips/{clip.id}", headers=JSON).json()
    assert single["tags"] == detail["items"][0]["tags"]
