from sqlalchemy import select

from app import sheet_elements
from app.models import SheetElement

JSON = {"Accept": "application/json"}


def names(db):
    db.expire_all()
    return [e.name for e in sheet_elements.ordered(db)]


def test_admin_edits_the_element_dictionary(client, db):
    listed = client.get("/admin/sheet-elements", headers=JSON).json()["items"]
    assert "Obowiązki przedmeczowe" in [item["name"] for item in listed]
    created = client.post("/admin/sheet-elements", data={"name": "  Nowy   element "}, headers=JSON)
    assert created.status_code == 200 and "Dodano element arkusza" in created.json()["notice"]
    assert names(db)[-1] == "Nowy element"
    for name, fragment in (("", "Podaj nazwę"), ("MECHANIKA", "już istnieje"), ("x" * 101, "najwyżej 100")):
        r = client.post("/admin/sheet-elements", data={"name": name}, headers=JSON)
        assert r.status_code == 422 and fragment in r.json()["detail"], name
    element = db.scalar(select(SheetElement).where(SheetElement.name == "Mechanika"))
    r = client.post(f"/admin/sheet-elements/{element.id}/update", data={"name": "Sędziowska mechanika"}, headers=JSON)
    assert "Sędziowska mechanika" in names(db) and "istniejące arkusze zostają" in r.json()["notice"]
    r = client.post(f"/admin/sheet-elements/{element.id}/update", data={"name": "ocena błędów"}, headers=JSON)
    assert r.status_code == 422 and "już istnieje" in r.json()["detail"]
    assert "Sędziowska mechanika" in names(db)
    client.post(f"/admin/sheet-elements/{element.id}/move", data={"direction": "up"}, headers=JSON)
    assert names(db)[1] == "Sędziowska mechanika"
    client.post(f"/admin/sheet-elements/{element.id}/active", data={"active": "0"}, headers=JSON)
    assert element.id not in [e.id for e in sheet_elements.ordered(db, active_only=True)]
    assert client.post(f"/admin/sheet-elements/{element.id}/delete", headers=JSON).status_code == 200
    assert "Sędziowska mechanika" not in names(db)
    assert client.post("/admin/sheet-elements/99999/delete", headers=JSON).status_code == 404
