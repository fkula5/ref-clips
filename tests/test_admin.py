from sqlalchemy import func, select

from app.models import Invite, User
from tests.helpers import JSON, make_user


def _invite_count(db):
    return db.scalar(select(func.count()).select_from(Invite))


def _users(client):
    r = client.get("/admin/users", headers=JSON)
    assert r.status_code == 200
    return r.json()


def test_users_list_shows_accounts_and_link_status(admin, db):
    make_user(db, ["coach"], email="a@example.com", name="Anna Trener")
    make_user(db, ["referee"], email="b@example.com", name="Bartek Nowy", password=False)
    make_user(db, ["referee"], email="c@example.com", name="Celina Stara", active=False)
    data = _users(admin[0])
    rows = {row["email"]: row for row in data["items"]}
    assert rows["a@example.com"]["roles"] == ["coach"] and rows["a@example.com"]["has_password"] is True
    assert rows["b@example.com"]["has_password"] is False
    assert rows["c@example.com"]["active"] is False and rows["a@example.com"]["active"] is True
    assert {"admin", "coach", "referee"} <= {role["value"] for role in data["roles"]}
    assert data["invite"] is None
    assert "password_hash" not in str(data)


def test_create_user_shows_link_once(admin, db):
    r = admin[0].post("/admin/users", headers=JSON, data={"name": "  Jan   Kowalski ", "email": " Jan@Example.COM ",
                                                          "roles": ["referee", "coach"]})
    assert r.status_code == 201
    assert r.json()["invite"].startswith("http://testserver/set-password/")
    assert r.headers["cache-control"] == "no-store"
    user = db.scalar(select(User).where(User.email == "jan@example.com"))
    assert user.name == "Jan Kowalski" and user.roles_in(1) == {"referee", "coach"} and user.password_hash is None
    assert db.scalar(select(Invite)).purpose == "activate"
    assert "set-password/" not in admin[0].get("/admin/users", headers=JSON).text


def test_create_user_uses_public_url_setting(admin, monkeypatch):
    from app import config
    monkeypatch.setattr(config, "PUBLIC_URL", "https://klipy.example.pl")
    r = admin[0].post("/admin/users", headers=JSON, data={"name": "X Y", "email": "x@example.com", "roles": ["coach"]})
    assert r.json()["invite"].startswith("https://klipy.example.pl/set-password/")


def test_create_user_validation(admin, db):
    make_user(db, ["coach"], email="zajety@example.com")
    cases = [
        ({"name": "A B", "email": "zly-adres", "roles": ["coach"]}, "e-mail"),
        ({"name": "", "email": "a@example.com", "roles": ["coach"]}, "imię"),
        ({"name": "A B", "email": "a@example.com", "roles": []}, "rolę"),
        ({"name": "A B", "email": "a@example.com", "roles": ["superadmin"]}, "Nieznana rola"),
        ({"name": "A B", "email": "ZAJETY@example.com", "roles": ["coach"]}, "już istnieje"),
    ]
    for data, fragment in cases:
        r = admin[0].post("/admin/users", headers=JSON, data=data)
        assert r.status_code == 422 and fragment in r.json()["detail"], data
    assert db.query(User).filter(User.email != "admin@example.com").count() == 1


def test_update_roles_sums_multiple_roles(admin, make_client, db):
    client, user = make_client("referee")
    r = admin[0].post(f"/admin/users/{user.id}/roles", headers=JSON, data={"roles": ["referee", "coach"]})
    assert r.status_code == 200
    db.expire_all()
    assert db.get(User, user.id).roles_in(1) == {"referee", "coach"}
    assert client.get("/matches/new", headers=JSON).status_code == 200
    assert admin[0].post(f"/admin/users/{user.id}/roles", headers=JSON, data={"roles": []}).status_code == 422


def test_cannot_remove_or_deactivate_last_admin(admin, db):
    client, me = admin
    r = client.post(f"/admin/users/{me.id}/roles", headers=JSON, data={"roles": ["coach"]})
    assert r.status_code == 422 and "co najmniej jeden aktywny administrator" in r.json()["detail"]
    r = client.post(f"/admin/users/{me.id}/active", headers=JSON, data={"active": "0"})
    assert r.status_code == 422
    db.expire_all()
    assert db.get(User, me.id).roles_in(1) == {"admin"} and db.get(User, me.id).is_active
    other = make_user(db, ["admin"], email="drugi@example.com")
    assert client.post(f"/admin/users/{me.id}/roles", headers=JSON, data={"roles": ["coach"]}).status_code == 200
    assert other.is_active


def test_deactivate_and_reactivate(admin, anon_client, make_client, db):
    client, user = make_client("coach", email="ktos@example.com")
    assert admin[0].post(f"/admin/users/{user.id}/active", headers=JSON, data={"active": "0"}).status_code == 200
    db.expire_all()
    assert not db.get(User, user.id).is_active
    assert admin[0].post(f"/admin/users/{user.id}/active", headers=JSON, data={"active": "1"}).status_code == 200
    db.expire_all()
    assert db.get(User, user.id).is_active
    assert admin[0].post("/admin/users/9999/active", headers=JSON, data={"active": "0"}).status_code == 404


def test_inactive_user_not_offered_in_crew_form(admin, db):
    make_user(db, ["referee"], email="a@example.com", name="Aktywny Sędzia")
    make_user(db, ["referee"], email="n@example.com", name="Nieaktywny Sędzia", active=False)
    make_user(db, ["coach"], email="t@example.com", name="Tylko Trener")
    names = [r["label"] for r in admin[0].get("/matches/new", headers=JSON).json()["referees"]]
    assert "Aktywny Sędzia" in names and "Nieaktywny Sędzia" not in names and "Tylko Trener" not in names


def test_created_invite_link_is_returned_once_and_never_stored_in_a_cookie_or_url(admin, db):
    client = admin[0]
    r = client.post("/admin/users", headers=JSON, follow_redirects=False,
                    data={"name": "Jan Nowak", "email": "jan@example.com", "roles": ["coach"]})
    assert r.status_code == 201 and r.json()["invite"].startswith("http://testserver/set-password/")
    assert "set-cookie" not in r.headers and "location" not in r.headers
    assert r.headers["cache-control"] == "no-store" and r.headers["referrer-policy"] == "no-referrer"
    listing = client.get("/admin/users", headers=JSON)
    assert listing.status_code == 200 and listing.json()["invite"] is None
    assert any(row["name"] == "Jan Nowak" for row in listing.json()["items"])
    assert "set-password" not in listing.text and "set-cookie" not in listing.headers
    assert _invite_count(db) == 1


def test_invite_link_works_and_a_new_invite_replaces_the_old_one(admin, make_client, anon_client, db):
    client = admin[0]
    _, user = make_client("referee", email="ref@example.com")
    r = client.post(f"/admin/users/{user.id}/invite", headers=JSON, follow_redirects=False)
    assert r.status_code == 200 and "set-cookie" not in r.headers
    link = r.json()["invite"].removeprefix("http://testserver")
    assert link.startswith("/set-password/")
    page = anon_client.get(link, headers=JSON).json()
    assert page["email"] == "ref@example.com" and page["name"] == user.name
    assert "set-password/" not in client.get("/admin/users", headers=JSON).text
    assert anon_client.get(link, headers=JSON).status_code == 200
    again = client.post(f"/admin/users/{user.id}/invite", headers=JSON).json()["invite"].removeprefix("http://testserver")
    assert again != link
    assert anon_client.get(link, headers=JSON).status_code == 410
    assert anon_client.get(again, headers=JSON).status_code == 200


def test_invite_for_inactive_or_validation_error_issues_no_link(admin, make_client, db):
    client = admin[0]
    _, user = make_client("referee", email="ref@example.com")
    client.post(f"/admin/users/{user.id}/active", headers=JSON, data={"active": "0"})
    before = _invite_count(db)
    r = client.post(f"/admin/users/{user.id}/invite", headers=JSON, follow_redirects=False)
    assert r.status_code == 422 and "nieaktywne" in r.json()["detail"] and "invite" not in r.json()
    r = client.post("/admin/users", headers=JSON, follow_redirects=False,
                    data={"name": "", "email": "x@example.com", "roles": ["coach"]})
    assert r.status_code == 422 and "refclips_invite" not in r.headers.get("set-cookie", "")
    assert _invite_count(db) == before


def test_users_notice_names_the_user_and_points_back_to_the_list(admin, make_client, db):
    client = admin[0]
    _, user = make_client("referee", name="Ala <b>Kot</b>")
    r = client.post(f"/admin/users/{user.id}/roles", headers=JSON, data={"roles": ["coach"]})
    assert r.status_code == 200
    assert r.json() == {"notice": "Zapisano role: Ala <b>Kot</b>.", "target": "/admin/users"}
    assert "set-cookie" not in r.headers


def test_admin_removing_own_admin_role_is_pointed_home(admin, db):
    client, me = admin
    make_user(db, ["admin"], email="drugi@example.com")
    r = client.post(f"/admin/users/{me.id}/roles", headers=JSON, data={"roles": ["coach"]})
    assert r.status_code == 200 and r.json()["target"] == "/"


def test_user_post_routes_still_require_csrf(admin, db):
    client = admin[0]
    del client.headers["X-CSRF-Token"]
    assert client.post("/admin/users", headers=JSON, follow_redirects=False,
                       data={"name": "A B", "email": "a@example.com", "roles": ["coach"]}).status_code == 403
    assert _invite_count(db) == 0
