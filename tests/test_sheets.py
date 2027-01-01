import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app import sheet_elements, sheets
from app.models import Match, MatchOfficial, Sheet, SheetCell, SheetColumn, SheetElement, SheetRow
from tests.helpers import SHEET_ELEMENT_NAMES, make_match
from tests.test_sheet_elements import names

JSON = {"Accept": "application/json"}


@pytest.fixture()
def world(db, make_client):
    """Match with CC = a referee account and U1 = a typed name; two coaches, an admin, a crew referee,
    an outsider.
    """
    crew_client, crew = make_client("referee", name="Sędzia Z Obsady")
    out_client, _ = make_client("referee", name="Sędzia Spoza Obsady")
    coach_client, coach = make_client("coach", name="Trener Autor")
    other_client, other = make_client("coach", name="Trener Inny")
    admin_client, _ = make_client("admin", name="Szef")
    match = make_match(db, officials=(("CC", crew), ("U1", "Kasia Żółć")), created_by=coach)
    return dict(crew=crew_client, crew_user=crew, outsider=out_client, coach=coach_client, coach_user=coach,
                other=other_client, other_user=other, admin=admin_client, match=match)


def open_sheet(w, who="coach"):
    r = w[who].post(f"/matches/{w['match'].id}/sheets", headers=JSON)
    assert r.status_code == 200, r.text
    return r.json()["id"]


def load(db, sheet_id) -> Sheet:
    db.expire_all()
    return db.get(Sheet, sheet_id)


def form(db, sheet_id, text="", **extra) -> dict:
    """Posted form: `text` in every comment field (and overall/recommendation), plus overrides by field
    name.
    """
    data = {k: text for k in sheets.form_values(load(db, sheet_id)) if k not in ("result", "difficulty")}
    return {"result": "", "difficulty": "", **data, **extra}


def publish(w, db, sheet_id, who="coach", **extra):
    data = form(db, sheet_id, difficulty="normalny", result="78:65", **extra)
    return w[who].post(f"/sheets/{sheet_id}/edit", data={**data, "action": "publish"}, headers=JSON)


def post_edit(w, sheet_id, who="coach", **data):
    return w[who].post(f"/sheets/{sheet_id}/edit", data=data, headers=JSON)


def sheet_json(w, sheet_id, who="coach"):
    r = w[who].get(f"/sheets/{sheet_id}/edit", headers=JSON)
    assert r.status_code == 200, r.text
    return r.json()


def set_crew(db, match_id, *crew):
    db.query(MatchOfficial).filter_by(match_id=match_id).delete()
    db.add_all(MatchOfficial(match_id=match_id, function=f, name=n) for f, n in crew)
    db.commit()
    db.expire_all()


def cell_field(sheet, element, official):
    row = next(r for r in sheet.rows if r.name == element)
    col = next(c for c in sheet.columns if official in c.label)
    return sheets.cell_key(row, col)


def test_open_creates_snapshot_once_and_reopens_the_same_sheet(world, db):
    first = open_sheet(world)
    assert open_sheet(world) == first
    sheet = load(db, first)
    assert [r.name for r in sheet.rows] == SHEET_ELEMENT_NAMES
    assert [c.label for c in sheet.columns] == ["CC · Sędzia Z Obsady", "U1 · Kasia Żółć"]
    assert db.scalar(select(func.count()).select_from(SheetCell)) == 20 and sheet.status == "draft"
    assert open_sheet(world, "other") != first
    assert db.scalar(select(func.count()).select_from(Sheet)) == 2


def test_unique_constraint_decides_a_race_and_blocks_duplicates(world, db, monkeypatch):
    sheet, created = sheets.create(db, world["match"], world["coach_user"], world["match"].workspace_id)
    db.commit()
    assert created
    with pytest.raises(IntegrityError):
        db.add(Sheet(match_id=world["match"].id, coach_id=world["coach_user"].id,
                     workspace_id=world["match"].workspace_id))
        db.flush()
    db.rollback()
    real, lookups = sheets._own, iter([None])  # the first lookup misses: another request created the sheet meanwhile
    monkeypatch.setattr(sheets, "_own", lambda *a: next(lookups, 1) or real(*a))
    again, created = sheets.create(db, world["match"], world["coach_user"], world["match"].workspace_id)
    assert again.id == sheet.id and not created
    assert db.scalar(select(func.count()).select_from(Sheet)) == 1


def test_match_without_crew_cannot_have_a_sheet(world, db):
    db.query(MatchOfficial).delete()
    db.commit()
    r = world["coach"].post(f"/matches/{world['match'].id}/sheets", headers=JSON)
    assert r.status_code == 422 and "obsady" in r.json()["detail"] and db.query(Sheet).count() == 0


@pytest.mark.parametrize("who,draft_status,published_status", [
    ("coach", 200, 200), ("other", 404, 200), ("admin", 404, 200), ("crew", 404, 200), ("outsider", 404, 404)])
def test_who_can_see_a_sheet(world, db, who, draft_status, published_status):
    sheet_id = open_sheet(world)
    assert world[who].get(f"/sheets/{sheet_id}", headers=JSON).status_code == draft_status
    assert publish(world, db, sheet_id).status_code == 200
    assert world[who].get(f"/sheets/{sheet_id}", headers=JSON).status_code == published_status


def test_a_hidden_sheet_looks_exactly_like_a_missing_one(world, db):
    sheet_id = open_sheet(world)
    publish(world, db, sheet_id)
    missing = world["outsider"].get("/sheets/99999", headers=JSON)
    assert missing.status_code == 404
    for method, url in (("get", f"/sheets/{sheet_id}"), ("get", f"/sheets/{sheet_id}/edit"),
                        ("post", f"/sheets/{sheet_id}/edit"), ("post", f"/sheets/{sheet_id}/delete")):
        r = getattr(world["outsider"], method)(url, headers=JSON)
        assert (r.status_code, r.json()) == (missing.status_code, missing.json()), url
    assert load(db, sheet_id) is not None


def test_match_detail_shows_only_the_sheets_the_user_may_see(world, db):
    sheet_id = open_sheet(world)

    def documents(who):
        return world[who].get(f"/api/frontend/matches/{world['match'].id}").json()["documents"]

    def listed(who):
        return [item for item in documents(who)["sheets"] if item["id"] == sheet_id]

    assert [(item["published"], item["can_edit"]) for item in listed("coach")] == [(False, True)]
    assert documents("coach")["can_start_sheet"] is False
    assert not listed("other") and documents("other")["can_start_sheet"] is True
    for who in ("crew", "outsider", "admin"):
        assert not listed(who) and documents(who)["sheets"] == [] and documents(who)["can_start_sheet"] is False, who
    publish(world, db, sheet_id)
    for who in ("crew", "other", "admin", "coach"):
        assert [item["published"] for item in listed(who)] == [True], who
    assert [item["can_edit"] for item in listed("other")] == [False]
    assert not listed("outsider") and documents("outsider")["sheets"] == []


@pytest.mark.parametrize("override,message", [
    ({"cell": "x" * 5001}, "najwyżej 5000 znaków (jest 5001)"),
    ({"result": "y" * 51}, "Wynik: najwyżej 50 znaków"),
    ({"difficulty": "bardzo"}, "Stopień trudności"),
])
def test_validation_error_keeps_the_stored_sheet_untouched(world, db, override, message):
    sheet_id = open_sheet(world)
    sheet = load(db, sheet_id)
    key = cell_field(sheet, "Mechanika", "CC")
    data = form(db, sheet_id, text="Ważna notatka", crew_note="Uwaga o parze", result="3:2")
    data[key] = override.pop("cell", "Długi tekst, którego nie wolno zgubić")
    data.update(override)
    r = post_edit(world, sheet_id, **data, action="save")
    assert r.status_code == 422 and message in r.json()["detail"]
    sheet = load(db, sheet_id)
    assert sheet.crew_note == "" and sheet.result == ""
    assert all(cell.text == "" for row in sheet.rows for cell in row.cells)


def test_save_stores_normalised_text_and_ignores_missing_fields(world, db):
    sheet_id = open_sheet(world)
    key = cell_field(load(db, sheet_id), "Mechanika", "CC")
    r = post_edit(world, sheet_id, **{key: "  Pierwsza\r\nDruga  ", "action": "save"})
    assert r.status_code == 200 and r.json() == {"id": sheet_id, "editing": True, "notes": []}
    _, row_id, column_id = key.split("_")
    assert db.get(SheetCell, (int(row_id), int(column_id))).text == "Pierwsza\nDruga"
    # a stale or partial form (fields missing) never wipes stored text
    post_edit(world, sheet_id, crew_note="Nowa", action="save")
    values = sheet_json(world, sheet_id)["values"]
    assert values[key] == "Pierwsza\nDruga" and values["crew_note"] == "Nowa"


def test_publishing_needs_a_difficulty_and_reports_empty_fields(world, db):
    sheet_id = open_sheet(world)
    key = cell_field(load(db, sheet_id), "Mechanika", "CC")
    r = post_edit(world, sheet_id, action="publish", difficulty="", **{key: "Tekst"})
    assert r.status_code == 422 and "Wybierz stopień trudności" in r.json()["detail"]
    assert load(db, sheet_id).status == "draft"
    r = post_edit(world, sheet_id, action="publish", difficulty="trudny", **{key: "Tekst"})
    assert r.status_code == 200 and r.json()["editing"] is False
    sheet = load(db, sheet_id)
    assert sheet.status == "published" and sheet.difficulty == "trudny" and not sheet.edited_after_publishing
    shown = world["coach"].get(f"/sheets/{sheet_id}", headers=JSON).json()
    assert shown["published"] is True and shown["author"] == "Trener Autor"
    assert shown["values"]["difficulty"] == "trudny" and shown["values"][key] == "Tekst"


def test_author_can_correct_a_published_sheet_and_the_change_is_marked(world, db):
    sheet_id = open_sheet(world)
    publish(world, db, sheet_id)
    sheet = load(db, sheet_id)
    sheet.updated_at = sheet.published_at
    db.commit()
    assert not load(db, sheet_id).edited_after_publishing
    r = post_edit(world, sheet_id, crew_note="Poprawka", action="save")
    assert r.status_code == 200 and r.json()["editing"] is False
    assert sheet_json(world, sheet_id)["values"]["crew_note"] == "Poprawka"
    assert load(db, sheet_id).edited_after_publishing
    r = post_edit(world, sheet_id, difficulty="", action="save")
    assert r.status_code == 422 and load(db, sheet_id).difficulty == "normalny"
    before = load(db, sheet_id).updated_at
    post_edit(world, sheet_id, crew_note="Poprawka", action="save")
    assert load(db, sheet_id).updated_at == before


def test_sheet_survives_dictionary_and_crew_changes(world, db):
    sheet_id = open_sheet(world)
    key = cell_field(load(db, sheet_id), "Mechanika", "CC")
    publish(world, db, sheet_id, **{key: "Dobra mechanika"})
    before = world["coach"].get(f"/sheets/{sheet_id}", headers=JSON).json()
    mech = db.scalar(select(SheetElement).where(SheetElement.name == "Mechanika"))
    sheet_elements.rename(db, mech, "Mechanika sędziowania")
    sheet_elements.set_active(db, db.scalar(select(SheetElement).where(SheetElement.name == "Przywództwo")), False)
    sheet_elements.create(db, "Nowy element")
    set_crew(db, world["match"].id, ("CC", "Ktoś Zupełnie Inny"), ("U1", "Kasia Żółć"))
    after = world["coach"].get(f"/sheets/{sheet_id}", headers=JSON).json()
    assert after == before
    labels = [field["label"] for column in after["columns"] for field in column["fields"]]
    assert "Mechanika sędziowania" not in labels and "Mechanika" in labels
    assert after["values"][key] == "Dobra mechanika" and after["columns"][0]["label"] == "CC · Sędzia Z Obsady"
    new = load(db, open_sheet(world, "other"))
    assert "Mechanika sędziowania" in [r.name for r in new.rows] and "Przywództwo" not in [r.name for r in new.rows]
    assert "Nowy element" in [r.name for r in new.rows] and new.columns[0].official_name == "Ktoś Zupełnie Inny"


def test_draft_crew_refresh_adds_columns_and_never_drops_text(world, db):
    sheet_id = open_sheet(world)
    sheet = load(db, sheet_id)
    mech_cc = cell_field(sheet, "Mechanika", "CC")
    mech_u1 = cell_field(sheet, "Mechanika", "U1")
    post_edit(world, sheet_id, action="save", **{mech_cc: "Tekst CC"})  # CC has text; U1 empty
    assert sheet_json(world, sheet_id)["changes"] == []
    set_crew(db, world["match"].id, ("CC", "Nowy Sędzia"), ("U2", "Trzeci"))
    assert sheet_json(world, sheet_id)["changes"]
    r = post_edit(world, sheet_id, action="refresh", **{mech_u1: "Wpisane tuż przed odświeżeniem"})
    sheet = load(db, sheet_id)
    labels = [c.label for c in sheet.columns]
    # the typed text was saved first, so the U1 column kept it and stayed; CC text stayed too (that
    # official left)
    assert r.status_code == 200 and "Zostawiono kolumnę CC · Sędzia Z Obsady" in " ".join(r.json()["notes"])
    assert labels[:2] == ["CC · Nowy Sędzia", "U2 · Trzeci"] or "CC · Nowy Sędzia" in labels
    assert "CC · Sędzia Z Obsady" in labels and "U1 · Kasia Żółć" in labels
    texts = [c.text for row in sheet.rows for c in row.cells]
    assert "Tekst CC" in texts and "Wpisane tuż przed odświeżeniem" in texts
    data = {k: "" for k in sheets.form_values(sheet) if k.startswith(("cell_", "overall_", "recommendation_"))}
    post_edit(world, sheet_id, **data, action="refresh")
    assert [c.label for c in load(db, sheet_id).columns] == ["CC · Nowy Sędzia", "U2 · Trzeci"]
    assert db.scalar(select(func.count()).select_from(SheetCell)) == 20  # 10 rows x 2 columns, nothing orphaned


def test_published_sheet_has_no_crew_refresh(world, db):
    sheet_id = open_sheet(world)
    publish(world, db, sheet_id)
    set_crew(db, world["match"].id, ("CC", "Nowy Sędzia"))
    assert sheet_json(world, sheet_id)["changes"] == []
    post_edit(world, sheet_id, action="refresh")
    assert [c.label for c in load(db, sheet_id).columns] == ["CC · Sędzia Z Obsady", "U1 · Kasia Żółć"]


def test_only_the_author_edits_and_deletion_rules(world, db):
    sheet_id = open_sheet(world)
    publish(world, db, sheet_id)
    for who in ("other", "admin", "crew"):
        assert world[who].get(f"/sheets/{sheet_id}/edit", headers=JSON).status_code == 403, who
        assert post_edit(world, sheet_id, who, crew_note="Cudze", action="save").status_code == 403
    assert world["coach"].post(f"/sheets/{sheet_id}/delete", headers=JSON).status_code == 403
    assert load(db, sheet_id).crew_note == ""
    r = world["admin"].post(f"/sheets/{sheet_id}/delete", headers=JSON)
    assert r.status_code == 200 and r.json() == {"match_id": world["match"].id} and db.query(Sheet).count() == 0


def test_author_deletes_a_draft_and_match_delete_cascades(world, db):
    sheet_id = open_sheet(world)
    assert world["other"].post(f"/sheets/{sheet_id}/delete", headers=JSON).status_code == 404
    assert world["coach"].post(f"/sheets/{sheet_id}/delete", headers=JSON).status_code == 200
    assert db.query(Sheet).count() == db.query(SheetRow).count() == db.query(SheetCell).count() == 0
    open_sheet(world)
    assert world["admin"].post(f"/matches/{world['match'].id}/delete", headers=JSON).status_code == 204
    assert db.query(Sheet).count() == db.query(SheetColumn).count() == db.query(SheetCell).count() == 0


@pytest.mark.parametrize("method,url", [("post", "/matches/{m}/sheets"), ("post", "/sheets/{s}/edit"),
                                        ("post", "/sheets/{s}/delete"), ("post", "/admin/sheet-elements")])
def test_state_changing_routes_require_csrf(world, db, method, url):
    sheet_id = open_sheet(world)
    who = "admin" if "admin" in url else "coach"
    r = getattr(world[who], method)(url.format(m=world["match"].id, s=sheet_id),
                                    headers={**JSON, "X-CSRF-Token": ""})
    assert r.status_code == 403 and "CSRF" in r.json()["detail"]
    assert load(db, sheet_id) is not None


def test_used_element_can_only_be_deactivated(client, world, db):
    open_sheet(world)
    element = db.scalar(select(SheetElement).where(SheetElement.name == "Mechanika"))
    r = client.post(f"/admin/sheet-elements/{element.id}/delete", headers=JSON)
    assert r.status_code == 409 and "jest użyty w arkuszach (1)" in r.json()["detail"]
    assert "Mechanika" in names(db)
    client.post(f"/admin/sheet-elements/{element.id}/active", data={"active": "0"}, headers=JSON)
    assert db.query(SheetRow).filter(SheetRow.name == "Mechanika").count() == 1


def test_published_sheet_protects_the_match_from_its_creator_but_not_from_an_admin(world, db, make_client):
    creator_client, creator = make_client("referee", name="Sędzia Twórca")
    world["match"].created_by = creator.id
    db.commit()
    match_id = world["match"].id

    def can_delete(client):
        return client.get(f"/api/frontend/matches/{match_id}").json()["can_delete"]

    other_draft = open_sheet(world, "other")
    assert can_delete(creator_client) is True  # someone else's draft does not count
    assert publish(world, db, open_sheet(world)).status_code == 200
    assert can_delete(creator_client) is False and can_delete(world["admin"]) is True
    assert creator_client.post(f"/matches/{match_id}/delete", headers=JSON).status_code == 403
    assert load(db, other_draft) is not None
    assert db.get(Match, match_id) is not None
