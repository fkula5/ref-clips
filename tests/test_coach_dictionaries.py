from sqlalchemy import select

from app import sheet_elements
from app.models import Category, SheetElement, UploadRejection
from app.timeutil import utcnow

JSON = {"Accept": "application/json"}


def category(db, name):
    db.expire_all()
    return db.scalar(select(Category).where(Category.name == name))


def test_coach_manages_categories(make_client, db):
    client, _ = make_client("coach")
    listing = client.get("/admin/categories", headers=JSON).json()
    assert "Faule" in listing["groups"] and listing["items"]
    r = client.post("/admin/categories", data={"name": "Faul trenera", "group": "Faule", "aliases": "ft"}, headers=JSON)
    assert r.status_code == 200 and "Dodano kategorię" in r.json()["notice"]
    created = category(db, "Faul trenera")
    assert created.alias_list == ["ft"] and created.is_active
    r = client.post(f"/admin/categories/{created.id}/update", headers=JSON,
                    data={"name": "Faul trenera 2", "group": "Inne", "aliases": "ft2"})
    assert "Zapisano kategorię" in r.json()["notice"]
    assert category(db, "Faul trenera 2").group_name == "Inne"
    client.post(f"/admin/categories/{created.id}/active", data={"active": "0"}, headers=JSON)
    assert not category(db, "Faul trenera 2").is_active
    assert client.post(f"/admin/categories/{created.id}/delete", headers=JSON).status_code == 200
    assert category(db, "Faul trenera 2") is None


def test_coach_manages_sheet_elements(make_client, db):
    client, _ = make_client("coach")
    assert "Obowiązki przedmeczowe" in [item["name"] for item in client.get("/admin/sheet-elements", headers=JSON).json()["items"]]
    r = client.post("/admin/sheet-elements", data={"name": "Element trenera"}, headers=JSON)
    assert "Dodano element arkusza" in r.json()["notice"]
    db.expire_all()
    element_id = db.scalar(select(SheetElement.id).where(SheetElement.name == "Element trenera"))
    client.post(f"/admin/sheet-elements/{element_id}/update", data={"name": "Element trenera 2"}, headers=JSON)
    client.post(f"/admin/sheet-elements/{element_id}/active", data={"active": "0"}, headers=JSON)
    db.expire_all()
    assert db.get(SheetElement, element_id).name == "Element trenera 2"
    assert element_id not in [e.id for e in sheet_elements.ordered(db, active_only=True)]
    assert client.post(f"/admin/sheet-elements/{element_id}/delete", headers=JSON).status_code == 200
    db.expire_all()
    assert db.get(SheetElement, element_id) is None


def test_referee_cannot_change_dictionaries(make_client, db):
    client, _ = make_client("referee")
    before = db.query(Category).count(), db.query(SheetElement).count()
    assert client.post("/admin/categories", data={"name": "Nie", "group": "Inne"}, headers=JSON).status_code == 403
    assert client.post("/admin/sheet-elements", data={"name": "Nie"}, headers=JSON).status_code == 403
    assert (db.query(Category).count(), db.query(SheetElement).count()) == before


def test_admin_access_and_sections_follow_the_roles(admin, make_client):
    def sections(client):
        return [item["id"] for item in client.get("/admin", headers=JSON).json()["sections"]]

    def can_access(client):
        return client.get("/api/frontend/session").json()["user"]["can_access_admin"]

    assert can_access(admin[0]) is True
    assert {"users", "categories", "sheet-elements", "leagues", "retention"} <= set(sections(admin[0]))

    coach, _ = make_client("coach")
    assert can_access(coach) is True
    assert sections(coach) == ["categories", "sheet-elements", "leagues", "tags"]
    assert coach.get("/admin/users", headers=JSON).status_code == 403
    assert coach.get("/admin/retention", headers=JSON).status_code == 403

    referee, _ = make_client("referee")
    assert can_access(referee) is False
    assert referee.get("/admin", headers=JSON).status_code == 403


def test_coach_does_not_see_the_disk_space_banner(admin, make_client, db):
    db.add(UploadRejection(created_at=utcnow(), size_bytes=1, free_bytes=0))
    db.commit()
    assert admin[0].get("/admin", headers=JSON).json()["rejected"] == 1
    coach, _ = make_client("coach")
    assert coach.get("/admin", headers=JSON).json()["rejected"] == 0
