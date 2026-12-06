"""Run by tests/test_vue_hosts.py in a child process: the Vue wiring in app/main.py is decided when the module
is imported, so each configuration needs its own interpreter. Prints one JSON object of observations.

Environment: REFCLIPS_DATA_DIR, REFCLIPS_FRONTEND_DIST and optionally REFCLIPS_VUE_HOSTS / REFCLIPS_VUE_FRONTEND.
"""
import json
import sys

from fastapi.testclient import TestClient

from app import accounts, config
from app.db import Base, SessionLocal, engine
from app.main import app
from app.models import AuditEvent, User
from app.seed import seed
from app.security import hash_password

HOSTS = sys.argv[1:]
HTML = {"Accept": "text/html"}


def snapshot(response):
    return {"status": response.status_code, "location": response.headers.get("location"),
            "type": response.headers.get("content-type", ""), "vary": response.headers.get("vary", ""),
            "referrer": response.headers.get("referrer-policy"), "text": response.text[:4000],
            "set_cookie": response.headers.get_list("set-cookie")}


def main():
    Base.metadata.create_all(engine)
    with SessionLocal() as db:
        seed(db)
        admin = User(email="admin@example.com", name="Admin", is_active=True, password_hash=hash_password("Haslo-testowe-123"))
        admin.set_roles(["admin"])
        db.add(admin)
        db.commit()
        token = accounts.create_session(db, admin)
        csrf = accounts.get_session(db, token).csrf_token

    out: dict = {"hosts": {}}
    for host in HOSTS:
        anon = TestClient(app, base_url=f"http://{host}")
        user = TestClient(app, base_url=f"http://{host}")
        user.cookies.set(config.SESSION_COOKIE, token)
        user.headers["X-CSRF-Token"] = csrf
        paths_html = ["/matches", "/clips", "/clips/12", "/admin", "/admin/users", "/admin/tags", "/admin/activity",
                      "/admin/audit", "/clips/new", "/self-assessments/new", "/clips/12/file", "/clips?view=classic", "/login", "/forgot-password",
                      "/sets/3", "/sets/3/clips/4", "/videos/5?t=3", "/videos/5/edit", "/settings/notifications",
                      "/s/abc", "/s/abc/zip", "/s/abc/clips/1/file", "/unsubscribe/abc"]
        seen = {"anon": {p: snapshot(anon.get(p, headers=HTML, follow_redirects=False)) for p in paths_html},
                "user": {p: snapshot(user.get(p, headers=HTML, follow_redirects=False))
                         for p in ("/matches", "/clips/12", "/admin/users", "/admin/tags", "/admin/activity",
                                   "/admin/audit", "/clips/new", "/self-assessments/new", "/self-assessments/new?view=classic", "/admin/retention",
                                   "/admin/retention?view=classic", "/admin/activity?view=classic",
                                   "/admin/audit?view=classic", "/groups/new", "/sets/new", "/groups/new?view=classic")}}
        with SessionLocal() as db:
            seen["classic_events"] = [(e.action, e.label, e.user_label) for e in
                                      db.query(AuditEvent).filter(AuditEvent.action == "view.classic").order_by(AuditEvent.id)]
            db.query(AuditEvent).delete()
            db.commit()
        seen["errors"] = {"user": snapshot(user.get("/no-such-page", headers=HTML, follow_redirects=False)),
                          "anon": snapshot(anon.get("/no-such-page", headers=HTML, follow_redirects=False)),
                          "json": snapshot(user.get("/no-such-page", headers={"Accept": "application/json"},
                                                    follow_redirects=False)),
                          "form": snapshot(user.post("/no-such-page", headers=HTML, follow_redirects=False))}
        seen["hx"] = snapshot(anon.get("/clips", headers={**HTML, "HX-Request": "true"}, follow_redirects=False))
        seen["json_session"] = snapshot(anon.get("/api/frontend/session", follow_redirects=False))
        seen["json_share"] = snapshot(anon.get("/s/abc", headers={"Accept": "application/json"}, follow_redirects=False))
        seen["assets"] = snapshot(anon.get("/assets/app.js", follow_redirects=False))
        seen["static"] = snapshot(anon.get("/static/app.css", follow_redirects=False))
        seen["health"] = snapshot(anon.get("/health", follow_redirects=False))

        # Sign in the way the Vue app does: bootstrap CSRF cookie, then the JSON login.
        fresh = TestClient(app, base_url=f"http://{host}")
        first = fresh.get("/api/frontend/csrf")
        second = fresh.get("/api/frontend/csrf")
        seen["csrf"] = {"first": snapshot(first), "second": snapshot(second),
                        "same_token": first.json()["csrf_token"] == second.json()["csrf_token"]}
        credentials = {"email": "admin@example.com", "password": "Haslo-testowe-123"}
        seen["login_without_csrf"] = snapshot(fresh.post("/api/frontend/login", data=credentials))
        login = fresh.post("/api/frontend/login", data=credentials, headers={"X-CSRF-Token": first.json()["csrf_token"]})
        seen["login"] = snapshot(login)
        session_csrf = login.json()["csrf_token"]
        seen["post_without_token"] = snapshot(fresh.post("/api/frontend/logout"))
        seen["post_with_token"] = snapshot(fresh.post("/api/frontend/logout", headers={"X-CSRF-Token": session_csrf}))
        out["hosts"][host] = seen
    json.dump(out, sys.stdout)


main()
