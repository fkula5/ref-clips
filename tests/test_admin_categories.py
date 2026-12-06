from sqlalchemy import select

from app import categories, services
from app.models import Category, Clip
from tests.helpers import JSON, category_named, make_match, make_ready_video, mark_periods


def cat(db, name) -> Category:
    db.expire_all()
    return db.scalar(select(Category).where(Category.name == name))


def post(client, path, **data):
    return client.post(path, data=data, headers=JSON)


def listing(client) -> dict:
    r = client.get("/admin/categories", headers=JSON)
    assert r.status_code == 200
    return r.json()


def notice(response) -> str:
    assert response.status_code == 200, response.text
    assert response.json()["target"] == "/admin/categories"
    return response.json()["notice"]


def detail(response) -> str:
    return response.json()["detail"]


def editor_categories(client, clip) -> dict[str, str]:
    r = client.get(f"/api/frontend/clips/{clip.id}")
    assert r.status_code == 200
    return {item["value"]: item["label"] for item in r.json()["editor"]["categories"]}


def add(client, name, group="Faule", aliases=""):
    return post(client, "/admin/categories", name=name, group=group, aliases=aliases)


def test_list_groups_categories_with_flags(client, db):
    data = listing(client)
    assert {"Faule", "Naruszenia", "Bez gwizdka", "Mechanika", "Inne"} <= set(data["groups"])
    rows = {row["name"]: row for row in data["items"]}
    assert rows["kroki"]["group"] == "Naruszenia" and rows["kroki"]["protected"] is False
    assert rows["kroki"]["active"] is True and rows["kroki"]["used"] == 0
    assert rows["własna"]["protected"] is True
    assert "krok" in rows["kroki"]["aliases"]


def test_add_category_appears_in_group_end_and_in_forms(client, db):
    r = add(client, "  Faul   w ataku ", "Faule", "faul atakujacego, atak faul")
    assert "Dodano kategorię" in notice(r)
    new = cat(db, "Faul w ataku")
    assert new.group_name == "Faule" and new.alias_list == ["faul atakujacego", "atak faul"] and new.is_active
    faule = [c.name for c in categories.ordered(db) if c.group_name == "Faule"]
    assert faule[-1] == "Faul w ataku"
    sorts = [c.sort for c in categories.ordered(db)]
    assert sorts == sorted(sorts) and len(set(sorts)) == len(sorts)
    assert "Faul w ataku" in [c.name for c in services.active_categories(db)]


def test_new_category_alias_is_recognised_by_notes_parser(client, db):
    add(client, "Faul w ataku", "Faule", "faul atakujacego")
    match = make_match(db)
    rows = services.parse_for_match(db, match, "1:00 CC Faul Atakującego")
    assert rows[0].category == "Faul w ataku"


def test_name_validation(client, db):
    cases = [("", "Podaj nazwę"), ("KROKI", "koliduje z kategorią „kroki”"), ("Wlasna", "koliduje z kategorią „własna”"),
             ("  osobisty ", "koliduje"), ("x" * 101, "najwyżej 100"), ("cc", "zarezerwowana"), ("???", "Podaj nazwę")]
    for name, fragment in cases:
        r = add(client, name)
        assert r.status_code == 422 and fragment in detail(r), name
    assert add(client, "Nowa", "Nieznana grupa").status_code == 422
    assert db.query(Category).filter(Category.name.in_(["Nowa", "cc", "???"])).count() == 0
    r = add(client, "Nowa nazwa", "Faule", "x")
    assert r.status_code == 200
    r = add(client, "kroki", "Naruszenia", "abc, def")
    assert r.status_code == 422 and "koliduje" in detail(r)
    assert cat(db, "Nowa nazwa") is not None and db.query(Category).filter(Category.name == "kroki").count() == 1


def test_name_uniqueness_ignores_case_and_polish_letters(client, db):
    assert add(client, "Żółw", "Inne").status_code == 200
    r = add(client, "zolw", "Inne")
    assert r.status_code == 422 and "koliduje" in detail(r)


def test_alias_conflicts_are_rejected(client, db):
    r = add(client, "Nowa A", "Naruszenia", "Krok")
    assert r.status_code == 422 and "„Krok” jest już używany przez kategorię „kroki”" in detail(r)
    r = add(client, "Nowa B", "Naruszenia", "szarza")
    assert r.status_code == 422 and "blok / szarża" in detail(r)
    r = add(client, "Nowa C", "Naruszenia", "AUT")
    assert r.status_code == 422 and "„aut”" in detail(r)
    r = add(client, "Nowa D", "Naruszenia", "u1")
    assert r.status_code == 422 and "zarezerwowany" in detail(r)
    post(client, f"/admin/categories/{cat(db, 'kroki').id}/active", active="0")
    assert add(client, "Nowa E", "Naruszenia", "traveling").status_code == 422
    assert db.query(Category).filter(Category.name.like("Nowa %")).count() == 0


def test_update_name_group_aliases(client, db):
    c = cat(db, "rotacja")
    r = post(client, f"/admin/categories/{c.id}/update", name="rotacja sędziów", group="Naruszenia",
             aliases="rotacje, obrót, obrót")
    assert "Zapisano kategorię" in notice(r)
    c = cat(db, "rotacja sędziów")
    assert c.group_name == "Naruszenia" and c.alias_list == ["rotacje", "obrót"]
    names = [x.name for x in categories.ordered(db)]
    assert names.index("rotacja sędziów") > names.index("goaltending / interferencja")
    groups = [x.group_name for x in categories.ordered(db)]
    assert groups == sorted(groups, key=lambda g: categories.GROUPS.index(g))
    match = make_match(db)
    video = make_ready_video(db, match)
    clip = Clip(match_id=match.id, video_id=video.id, time_sec=5, category_id=c.id)
    db.add(clip)
    db.commit()
    assert post(client, f"/admin/categories/{c.id}/update", name="rotacja 2", group="Naruszenia", aliases="").status_code == 200
    db.expire_all()
    assert db.get(Clip, clip.id).category_label == "rotacja 2"


def test_update_validation_rejects_a_taken_name_and_allows_the_own_one(client, db):
    c = cat(db, "rotacja")
    r = post(client, f"/admin/categories/{c.id}/update", name="kroki", group="Mechanika", aliases="x")
    assert r.status_code == 422 and "koliduje" in detail(r)
    assert cat(db, "rotacja") is not None
    assert post(client, f"/admin/categories/{c.id}/update", name="Rotacja", group="Mechanika", aliases="rotacje, rotacji").status_code == 200
    assert post(client, "/admin/categories/99999/update", name="X", group="Inne", aliases="").status_code == 404


def test_deactivation_hides_from_forms_and_parser_but_keeps_existing_clips(client, db):
    kroki = cat(db, "kroki")
    match = make_match(db)
    video = mark_periods(db, make_ready_video(db, match))
    clip = Clip(match_id=match.id, video_id=video.id, time_sec=50, category_id=kroki.id, whole_team=True,
                description="stary", described_at=services.utcnow())
    db.add(clip)
    db.commit()
    assert "Kategoria „kroki” jest teraz nieaktywna" in notice(post(client, f"/admin/categories/{kroki.id}/active", active="0"))
    assert not cat(db, "kroki").is_active
    assert "kroki" not in [c.name for c in services.active_categories(db)]
    assert services.parse_for_match(db, match, "1:00 CC kroki")[0].category is None
    other = Clip(match_id=match.id, video_id=video.id, time_sec=60)
    db.add(other)
    db.commit()
    assert str(kroki.id) not in editor_categories(client, other)
    assert editor_categories(client, clip)[str(kroki.id)] == "kroki"
    r = client.post(f"/clips/{clip.id}/update", headers=JSON,
                    data={"official": "team", "category_id": str(kroki.id), "description": "nowy opis"})
    assert r.status_code == 204
    db.refresh(clip)
    assert clip.category_id == kroki.id and clip.description == "nowy opis"
    r = client.post(f"/clips/{other.id}/update", headers=JSON, data={"official": "team", "category_id": str(kroki.id)})
    assert r.status_code == 422 and "nieaktywna" in detail(r)
    assert str(kroki.id) in [o["value"] for o in client.get("/api/frontend/clips").json()["options"]["category_id"]]
    post(client, f"/admin/categories/{kroki.id}/active", active="1")
    assert services.parse_for_match(db, match, "1:00 CC kroki")[0].category == "kroki"


def test_inactive_category_not_accepted_by_notes_commit(client, db):
    match = make_match(db)
    video = make_ready_video(db, match)
    kroki = cat(db, "kroki")
    post(client, f"/admin/categories/{kroki.id}/active", active="0")
    r = client.post(f"/videos/{video.id}/notes/commit", headers=JSON, data={
        "count": "1", "include_0": "1", "time_0": "1:00", "category_0": str(kroki.id), "desc_0": "x"})
    assert r.status_code == 200 and r.json() == {"created": 1, "skipped": 0}
    assert db.query(Clip).one().category_id is None


def test_custom_category_cannot_be_deactivated_or_deleted(client, db):
    own = cat(db, "własna")
    r = post(client, f"/admin/categories/{own.id}/active", active="0")
    assert r.status_code == 422 and "nie można dezaktywować" in detail(r) and cat(db, "własna").is_active
    r = post(client, f"/admin/categories/{own.id}/delete")
    assert r.status_code == 422 and "nie można usunąć" in detail(r) and cat(db, "własna") is not None
    assert {row["name"]: row["protected"] for row in listing(client)["items"]}["własna"] is True


def test_used_category_cannot_be_deleted_but_unused_can(client, db):
    kroki = cat(db, "kroki")
    match = make_match(db)
    video = make_ready_video(db, match)
    db.add(Clip(match_id=match.id, video_id=video.id, time_sec=5, category_id=kroki.id))
    db.commit()
    r = post(client, f"/admin/categories/{kroki.id}/delete")
    assert r.status_code == 409 and "użyta w klipach (1)" in detail(r) and cat(db, "kroki") is not None
    assert {row["name"]: row["used"] for row in listing(client)["items"]}["kroki"] == 1
    assert add(client, "Tymczasowa", "Inne").status_code == 200
    r = post(client, f"/admin/categories/{cat(db, 'Tymczasowa').id}/delete")
    assert "Usunięto kategorię" in notice(r) and cat(db, "Tymczasowa") is None
    assert [c.sort for c in categories.ordered(db)] == sorted(c.sort for c in categories.ordered(db))


def test_move_within_group(client, db):
    def names():
        return [c.name for c in categories.ordered(db) if c.group_name == "Faule"]
    before = names()
    c = cat(db, before[1])
    assert post(client, f"/admin/categories/{c.id}/move", direction="up").status_code == 200
    db.expire_all()
    assert names()[:2] == [before[1], before[0]] and names()[2:] == before[2:]
    assert post(client, f"/admin/categories/{c.id}/move", direction="up").status_code == 200
    db.expire_all()
    assert names()[0] == before[1]
    assert post(client, f"/admin/categories/{c.id}/move", direction="down").status_code == 200
    db.expire_all()
    assert names() == before
    last = cat(db, before[-1])
    post(client, f"/admin/categories/{last.id}/move", direction="down")
    db.expire_all()
    assert names() == before
    assert post(client, f"/admin/categories/{c.id}/move", direction="sideways").status_code == 422
    other = [c.name for c in services.active_categories(db) if c.group_name == "Faule"]
    assert other == before


def test_seeded_dictionary_has_no_alias_conflicts(db):
    """The panel's rules must not reject saving the default categories because of conflicts in the seed."""
    seen: dict[str, str] = {}
    for c in db.scalars(select(Category)):
        for text in (c.name, *c.alias_list):
            from app.textutil import normalize
            key = normalize(text)
            assert seen.setdefault(key, c.name) == c.name, f"{text!r}: {c.name} / {seen[key]}"


def test_category_id_lookup_unchanged_for_helpers(db):
    assert category_named(db, "kroki") == cat(db, "kroki").id


ADMIN_ONLY_ROUTES = [
    ("get", "/admin/users"), ("get", "/admin/retention"), ("post", "/admin/users"),
    ("post", "/admin/retention"), ("post", "/admin/videos/1/purge"),
]
DICTIONARY_ROUTES = [
    ("get", "/admin/categories"), ("post", "/admin/categories"), ("post", "/admin/categories/1/update"),
    ("post", "/admin/categories/1/active"), ("post", "/admin/categories/1/move"),
    ("post", "/admin/categories/1/delete"),
    ("get", "/admin/sheet-elements"), ("post", "/admin/sheet-elements"),
    ("post", "/admin/sheet-elements/1/update"), ("post", "/admin/sheet-elements/1/active"),
    ("post", "/admin/sheet-elements/1/move"), ("post", "/admin/sheet-elements/1/delete"),
    ("get", "/admin/leagues"), ("post", "/admin/leagues"), ("post", "/admin/leagues/1/update"),
    ("post", "/admin/leagues/1/active"), ("post", "/admin/leagues/1/move"), ("post", "/admin/leagues/1/delete"),
]
ADMIN_ROUTES = [("get", "/admin"), *ADMIN_ONLY_ROUTES, *DICTIONARY_ROUTES]


def test_anonymous_gets_401_on_every_admin_route(anon_client):
    for method, path in ADMIN_ROUTES:
        r = getattr(anon_client, method)(path, headers=JSON, follow_redirects=False)
        assert r.status_code == 401, (method, path, r.status_code)


def test_roles_without_admin_areas_get_403_on_every_admin_route(make_client, db):
    for roles in (("referee",), ()):
        client, _ = make_client(*roles)
        for method, path in ADMIN_ROUTES:
            r = getattr(client, method)(path, headers=JSON, follow_redirects=False)
            assert r.status_code == 403, (roles, method, path, r.status_code)


def test_coach_gets_403_on_users_and_retention_but_not_on_dictionaries(make_client, db):
    for roles in (("coach",), ("coach", "referee")):
        client, _ = make_client(*roles)
        for method, path in ADMIN_ONLY_ROUTES:
            r = getattr(client, method)(path, headers=JSON, follow_redirects=False)
            assert r.status_code == 403, (roles, method, path, r.status_code)
        for method, path in DICTIONARY_ROUTES:
            r = getattr(client, method)(path, headers=JSON, follow_redirects=False)
            assert r.status_code != 403, (roles, method, path, r.status_code)


def test_admin_post_routes_require_csrf_token(admin, db):
    client = admin[0]
    del client.headers["X-CSRF-Token"]
    for path in ("/admin/categories", "/admin/retention", "/admin/categories/1/delete", "/admin/videos/1/purge"):
        assert client.post(path, headers=JSON, data={"days": "10"}).status_code == 403, path
    assert db.query(Category).count() > 0 and services.retention_days(db) == 30


def test_category_posts_answer_with_a_notice_and_the_list_to_return_to(admin, db):
    client = admin[0]
    r = post(client, "/admin/categories", name="Przekierowanie", group="Inne", aliases="")
    assert r.json() == {"notice": "Dodano kategorię „Przekierowanie”.", "target": "/admin/categories"}
    assert "set-cookie" not in r.headers and r.headers["cache-control"] == "no-store"
    c = cat(db, "Przekierowanie")
    for path, data in ((f"/admin/categories/{c.id}/update", {"name": "Przekierowanie 2", "group": "Inne", "aliases": ""}),
                       (f"/admin/categories/{c.id}/active", {"active": "0"}),
                       (f"/admin/categories/{c.id}/move", {"direction": "down"}),
                       (f"/admin/categories/{c.id}/delete", {})):
        r = post(client, path, **data)
        assert r.status_code == 200 and r.json()["target"] == "/admin/categories", path
    assert cat(db, "Przekierowanie 2") is None
    r = post(client, "/admin/categories", name="", group="Inne", aliases="x")
    assert r.status_code == 422 and detail(r)
