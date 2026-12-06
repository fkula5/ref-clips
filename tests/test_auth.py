import re
from datetime import timedelta

import pytest
from sqlalchemy import select

from app import accounts, auth, config, security
from app.main import app
from app.models import AuthSession, Invite, LoginAttempt, User
from app.timeutil import utcnow
from tests.conftest import login_client
from tests.helpers import JSON, PASSWORD, anon_csrf_headers, api_login, make_match, make_user


def test_login_ok_sets_secure_cookie_and_hashes_token(anon_client, db):
    make_user(db, ["coach"], email="jan@example.com")
    r = api_login(anon_client, "  Jan@Example.com ")
    assert r.status_code == 200 and r.json()["user"]["email"] == "jan@example.com"
    cookie = r.headers["set-cookie"]
    assert config.SESSION_COOKIE in cookie and "HttpOnly" in cookie
    assert "SameSite=lax" in cookie and "Secure" not in cookie  # must work locally over http
    token = anon_client.cookies.get(config.SESSION_COOKIE)
    session = db.scalar(select(AuthSession))
    assert session.token_hash == security.hash_token(token) != token
    assert session.expires_at > utcnow() + timedelta(days=29)
    assert anon_client.get("/api/frontend/session").status_code == 200


def test_cookie_secure_flag_is_configurable(anon_client, db, monkeypatch):
    make_user(db, email="jan@example.com")
    headers = anon_csrf_headers(anon_client)  # the CSRF cookie is not Secure yet (the test runs over http)
    monkeypatch.setattr(config, "COOKIE_SECURE", True)
    r = anon_client.post("/api/frontend/login", data={"email": "jan@example.com", "password": PASSWORD}, headers=headers)
    assert "Secure" in r.headers["set-cookie"]


def test_login_wrong_password_and_unknown_user_look_the_same(anon_client, db):
    make_user(db, email="jan@example.com")
    bad_pass = api_login(anon_client, "jan@example.com", "zle-haslo-123")
    unknown = api_login(anon_client, "nikt@example.com", "zle-haslo-123")
    assert bad_pass.status_code == unknown.status_code == 401
    assert bad_pass.json() == unknown.json() == {"detail": "Nieprawidłowy e-mail lub hasło."}
    assert config.SESSION_COOKIE not in anon_client.cookies
    assert db.scalar(select(AuthSession)) is None


def test_inactive_user_cannot_log_in(anon_client, db):
    make_user(db, email="jan@example.com", active=False)
    assert api_login(anon_client, "jan@example.com").status_code == 401


def test_user_without_password_cannot_log_in(anon_client, db):
    make_user(db, email="jan@example.com", password=False)
    assert api_login(anon_client, "jan@example.com", "").status_code == 401


def test_login_throttled_per_account(anon_client, db):
    make_user(db, email="jan@example.com")
    for _ in range(config.LOGIN_MAX_ATTEMPTS):
        assert api_login(anon_client, "jan@example.com", "zle-haslo-123").status_code == 401
    r = api_login(anon_client, "jan@example.com")
    assert r.status_code == 429 and "Zbyt wiele" in r.json()["detail"]
    assert db.query(LoginAttempt).count() == config.LOGIN_MAX_ATTEMPTS  # blocked attempts do not extend the block
    for attempt in db.scalars(select(LoginAttempt)):
        attempt.attempted_at = utcnow() - timedelta(minutes=config.LOGIN_WINDOW_MINUTES + 1)
    db.commit()
    assert api_login(anon_client, "jan@example.com").status_code == 200


def test_login_throttled_per_ip(anon_client, db):
    make_user(db, email="jan@example.com")
    for i in range(config.LOGIN_MAX_ATTEMPTS):
        api_login(anon_client, f"nikt{i}@example.com", "zle-haslo-123")
    assert api_login(anon_client, "jan@example.com").status_code == 429


def test_throttle_ignores_other_ip(db):
    for _ in range(config.LOGIN_MAX_ATTEMPTS):
        db.add(LoginAttempt(email="jan@example.com", ip="1.1.1.1", attempted_at=utcnow()))
    db.commit()
    assert accounts.is_throttled(db, "jan@example.com", "2.2.2.2")
    assert not accounts.is_throttled(db, "kto@example.com", "2.2.2.2")
    assert accounts.is_throttled(db, "kto@example.com", "1.1.1.1")


@pytest.mark.parametrize("target,expected", [
    ("/ok?a=1", "/ok?a=1"), ("/", "/"), ("/clips?match_id=3&x=y", "/clips?match_id=3&x=y"),
    ("/\t/evil.com", "/"), ("/\n/evil.com", "/"), ("/\r/evil.com", "/"), ("//evil.com", "/"),
    ("/\\evil.com", "/"), ("https://evil.com", "/"), ("http:evil.com", "/"), (" /x", "/"),
    ("/x ", "/"), ("\t/x", "/"), ("/\u00a0/evil.com", "/"), ("evil.com", "/"), ("", "/"),
    ("/a\x00b", "/"),
])
def test_safe_next(target, expected):
    from app.routers.auth import safe_next
    assert safe_next(target) == expected


def test_successful_login_clears_failure_counter_for_that_email(anon_client, db):
    make_user(db, email="jan@example.com")
    for _ in range(config.LOGIN_MAX_ATTEMPTS - 1):
        api_login(anon_client, "jan@example.com", "zle-haslo-123")
    assert api_login(anon_client, "jan@example.com").status_code == 200
    assert db.query(LoginAttempt).filter_by(email="jan@example.com").count() == 0
    anon_client.cookies.delete(config.SESSION_COOKIE)
    assert api_login(anon_client, "jan@example.com", "zle-haslo-123").status_code == 401  # 1 failure after a success, no lockout
    assert not accounts.is_throttled(db, "jan@example.com", "1.2.3.4")


def test_successful_login_keeps_ip_failures(db):
    make_user(db, email="jan@example.com")
    db.add(LoginAttempt(email="inny@example.com", ip="9.9.9.9", attempted_at=utcnow()))
    db.add(LoginAttempt(email="jan@example.com", ip="9.9.9.9", attempted_at=utcnow()))
    db.commit()
    accounts.authenticate(db, "jan@example.com", PASSWORD, "9.9.9.9")
    assert [a.email for a in db.scalars(select(LoginAttempt))] == ["inny@example.com"]


def test_logout_ends_session(make_client, db):
    client, _ = make_client("coach")
    token = client.cookies.get(config.SESSION_COOKIE)
    assert client.get("/api/frontend/session").status_code == 200
    r = client.post("/api/frontend/logout", headers=JSON)
    assert r.status_code == 204
    assert db.scalar(select(AuthSession).where(AuthSession.token_hash == security.hash_token(token))) is None
    client.cookies.set(config.SESSION_COOKIE, token)
    assert client.get("/api/frontend/session").status_code == 401


def test_expired_session_is_rejected(make_client, db):
    client, _ = make_client("coach")
    session = db.scalar(select(AuthSession))
    session.expires_at = utcnow() - timedelta(seconds=1)
    db.commit()
    assert client.get("/api/frontend/session").status_code == 401
    assert client.get("/matches/new", headers=JSON).status_code == 401
    assert client.get("/api/status").status_code == 401


def test_session_is_refreshed_with_new_cookie(make_client, db):
    client, _ = make_client("coach")
    session = db.scalar(select(AuthSession))
    session.expires_at = utcnow() + timedelta(days=5)
    db.commit()
    r = client.get("/api/frontend/session")
    assert config.SESSION_COOKIE in r.headers.get("set-cookie", "")
    db.refresh(session)
    assert session.expires_at > utcnow() + timedelta(days=29)
    assert config.SESSION_COOKIE not in client.get("/api/frontend/session").headers.get("set-cookie", "")


def test_deactivated_user_loses_session(make_client, admin, db):
    client, user = make_client("coach")
    assert client.get("/api/frontend/session").status_code == 200
    r = admin[0].post(f"/admin/users/{user.id}/active", data={"active": "0"}, headers=JSON)
    assert r.status_code == 200
    assert client.get("/api/status").status_code == 401
    assert db.scalar(select(AuthSession).where(AuthSession.user_id == user.id)) is None


def test_anonymous_requests_answer_401(anon_client):
    for path in ("/api/frontend/session", "/api/frontend/matches", "/api/status", "/api/videos/1/state", "/matches/new",
                 "/clips?match_id=3"):
        r = anon_client.get(path, headers=JSON, follow_redirects=False)
        assert r.status_code == 401 and r.json()["detail"], path
    r = anon_client.post("/matches", data={"date": "2026-10-28"}, headers=JSON, follow_redirects=False)
    assert r.status_code == 401


# Public clip and recording links (/s/<code>): no session, read only; tests/test_share.py checks them.
# /unsubscribe/<token>: the token is the proof; tests/test_digest_web.py checks it.
PUBLIC_PATHS = {"/login", "/forgot-password", "/set-password/{token}", "/health", "/s/{code}", "/s/{code}/clips/{position}/file",
                "/s/{code}/clips/{position}/download", "/s/{code}/zip", "/s/{code}/video/file",
                "/s/{code}/video/download", "/unsubscribe/{token}", "/api/frontend/csrf", "/api/frontend/login"}


def test_every_route_requires_login_except_public_ones(anon_client):
    """Sweep of all app routes without a session: apart from login and static files none may answer
    anything but 401.
    """
    checked = 0
    for path, operations in app.openapi()["paths"].items():
        if path in PUBLIC_PATHS:
            continue
        concrete = re.sub(r"\{[^}]+\}", "1", path)
        for method in operations:
            r = anon_client.request(method.upper(), concrete, headers=JSON, follow_redirects=False)
            assert r.status_code == 401, f"{method} {path} -> {r.status_code}"
            checked += 1
    assert checked > 25


def test_static_files_are_public(anon_client):
    assert anon_client.get("/static/app.css").status_code == 200
    assert anon_client.get("/static/vendor/htmx-2.0.4.min.js").status_code == 200  # HTMX is served locally, no CDN


def test_api_docs_are_not_exposed(anon_client):
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert anon_client.get(path, follow_redirects=False).status_code == 404


def test_csrf_missing_or_wrong_token_is_rejected(make_client, db):
    client, _ = make_client("admin")
    good = client.headers.pop("X-CSRF-Token")
    match = make_match(db)
    url = f"/matches/{match.id}/delete"
    assert client.post(url, headers=JSON).status_code == 403
    assert client.post(url, headers={**JSON, "X-CSRF-Token": "zly-token"}).status_code == 403
    assert client.post(url, headers=JSON, data={"csrf_token": "zly-token"}).status_code == 403
    assert client.post("/api/videos/1/marks", json={"time_sec": 1}).status_code == 403
    assert db.get(type(match), match.id) is not None
    assert client.post(url, headers={**JSON, "X-CSRF-Token": good}).status_code == 204
    db.expunge_all()
    assert db.get(type(match), match.id) is None


def test_csrf_token_is_bound_to_session(make_client, db):
    a, _ = make_client("admin")
    b, _ = make_client("admin")
    match = make_match(db)
    r = a.post(f"/matches/{match.id}/delete", headers={**JSON, "X-CSRF-Token": b.headers["X-CSRF-Token"]})
    assert r.status_code == 403
    assert db.get(type(match), match.id) is not None


def test_csrf_login_requires_the_cookie_token(anon_client, db):
    make_user(db, email="jan@example.com")
    credentials = {"email": "jan@example.com", "password": PASSWORD}
    anon_client.get("/api/frontend/csrf")
    assert anon_client.post("/api/frontend/login", data=credentials, headers=JSON).status_code == 403
    assert anon_client.post("/api/frontend/login", data=credentials,
                            headers={**JSON, "X-CSRF-Token": "cudzy"}).status_code == 403
    assert config.SESSION_COOKIE not in anon_client.cookies


def invite_link(admin_client, **form):
    r = admin_client.post("/admin/users", headers=JSON, data={"roles": ["referee"], **form})
    assert r.status_code == 201, r.text
    return r.json()["invite"]


def link_path(link) -> str:
    return "/" + link.split("/", 3)[3]


def set_password(anon_client, link, password=PASSWORD, password2=None):
    return anon_client.post(link_path(link), data={"password": password, "password2": password2 or password},
                            headers=anon_csrf_headers(anon_client))


def test_invite_is_single_use(admin, anon_client, db):
    link = invite_link(admin[0], name="Nowy Sędzia", email="Nowy@Example.com")
    user = db.scalar(select(User).where(User.email == "nowy@example.com"))
    assert user.password_hash is None and user.roles == {"referee"}
    raw_token = link.rsplit("/", 1)[1]
    assert db.scalar(select(Invite)).token_hash == security.hash_token(raw_token) != raw_token
    page = anon_client.get(link_path(link), headers=JSON)
    assert page.status_code == 200 and page.json()["name"] == "Nowy Sędzia"
    r = set_password(anon_client, link)
    assert r.status_code == 204
    assert api_login(anon_client, "nowy@example.com").status_code == 200
    assert anon_client.get(link_path(link), headers=JSON).status_code == 410
    anon_client.cookies.clear()
    assert set_password(anon_client, link, "inne-haslo-12345").status_code == 410
    assert api_login(anon_client, "nowy@example.com", "inne-haslo-12345").status_code == 401


def test_invite_expires_after_seven_days(admin, anon_client, db):
    link = invite_link(admin[0], name="Nowy", email="nowy@example.com")
    invite = db.scalar(select(Invite))
    assert timedelta(days=6, hours=23) < invite.expires_at - utcnow() <= timedelta(days=7)
    invite.expires_at = utcnow() - timedelta(seconds=1)
    db.commit()
    assert anon_client.get(link_path(link), headers=JSON).status_code == 410
    assert set_password(anon_client, link).status_code == 410
    assert db.scalar(select(User).where(User.email == "nowy@example.com")).password_hash is None


def test_set_password_validation(admin, anon_client, db):
    link = invite_link(admin[0], name="Nowy", email="nowy@example.com")
    assert set_password(anon_client, link, "krotkie").status_code == 422
    assert set_password(anon_client, link, PASSWORD, "inne-haslo-12345").status_code == 422
    assert db.scalar(select(User).where(User.email == "nowy@example.com")).password_hash is None
    assert set_password(anon_client, link).status_code == 204


def test_set_password_requires_csrf_cookie(admin, anon_client):
    link = invite_link(admin[0], name="Nowy", email="nowy@example.com")
    r = anon_client.post(link_path(link), data={"password": PASSWORD, "password2": PASSWORD}, headers=JSON)
    assert r.status_code == 403


def test_unknown_invite_token(anon_client):
    assert anon_client.get("/set-password/niema-takiego", headers=JSON).status_code == 410


def test_new_invite_invalidates_previous_one(admin, anon_client, db):
    first = invite_link(admin[0], name="Nowy", email="nowy@example.com")
    user = db.scalar(select(User).where(User.email == "nowy@example.com"))
    second = admin[0].post(f"/admin/users/{user.id}/invite", headers=JSON).json()["invite"]
    assert first != second
    assert anon_client.get(link_path(first), headers=JSON).status_code == 410
    assert anon_client.get(link_path(second), headers=JSON).status_code == 200


def test_password_reset_link(admin, anon_client, make_client, db):
    victim, user = make_client("coach", email="ofiara@example.com")
    assert victim.get("/api/frontend/session").status_code == 200
    link = admin[0].post(f"/admin/users/{user.id}/invite", headers=JSON).json()["invite"]
    assert db.scalar(select(Invite)).purpose == "reset"
    assert set_password(anon_client, link, "nowe-haslo-98765").status_code == 204
    assert victim.get("/api/status").status_code == 401
    assert api_login(anon_client, "ofiara@example.com", PASSWORD).status_code == 401
    assert api_login(anon_client, "ofiara@example.com", "nowe-haslo-98765").status_code == 200


def test_inactive_user_invite_does_not_work(admin, anon_client, db):
    link = invite_link(admin[0], name="Nowy", email="nowy@example.com")
    user = db.scalar(select(User).where(User.email == "nowy@example.com"))
    admin[0].post(f"/admin/users/{user.id}/active", data={"active": "0"}, headers=JSON)
    assert anon_client.get(link_path(link), headers=JSON).status_code == 410
    assert admin[0].post(f"/admin/users/{user.id}/invite", headers=JSON).status_code == 422


def test_no_public_registration(anon_client):
    for path in ("/register", "/signup", "/users/new"):
        assert anon_client.get(path, headers=JSON, follow_redirects=False).status_code in (401, 404)
    assert anon_client.post("/admin/users", headers=JSON,
                            data={"email": "x@example.com", "name": "X", "roles": ["admin"]}).status_code == 401


def test_create_admin_command(db, monkeypatch, anon_client):
    from app import create_admin
    monkeypatch.setattr(create_admin, "init_db", lambda: None)
    argv = ["--email", "Szef@Example.com", "--name", "Szef Admin", "--password", "bardzo-dlugie-haslo"]
    assert create_admin.main(argv) == 0
    user = db.scalar(select(User).where(User.email == "szef@example.com"))
    assert user.roles == {"admin"} and user.is_active
    assert api_login(anon_client, "szef@example.com", "bardzo-dlugie-haslo").status_code == 200
    assert create_admin.main([*argv[:-1], "inne-bardzo-dlugie-haslo"]) == 0
    db.expire_all()
    assert db.query(User).count() == 1
    assert security.verify_password(user.password_hash, "inne-bardzo-dlugie-haslo")
    assert create_admin.main([*argv[:-1], "krotkie"]) == 1


def test_create_admin_prompts(db, monkeypatch):
    from app import create_admin
    monkeypatch.setattr(create_admin, "init_db", lambda: None)
    answers = iter(["admin@example.com", "Ala Admin"])
    monkeypatch.setattr("builtins.input", lambda _prompt: next(answers))
    monkeypatch.setattr("getpass.getpass", lambda _prompt: "hasło-z-pytania-123")
    assert create_admin.main([]) == 0
    assert db.scalar(select(User).where(User.email == "admin@example.com")).name == "Ala Admin"


def _request(headers: dict, peer="172.18.0.5"):
    from starlette.requests import Request
    return Request({"type": "http", "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()],
                    "client": (peer, 5000)})


def test_client_ip_ignores_forwarded_header_without_trust_proxy(monkeypatch):
    monkeypatch.setattr(config, "TRUST_PROXY", False)
    assert auth.client_ip(_request({"X-Forwarded-For": "203.0.113.7"})) == "172.18.0.5"


def test_client_ip_uses_address_added_by_proxy(monkeypatch):
    monkeypatch.setattr(config, "TRUST_PROXY", True)
    assert auth.client_ip(_request({"X-Forwarded-For": "203.0.113.7"})) == "203.0.113.7"
    assert auth.client_ip(_request({"X-Forwarded-For": "2001:db8::1"})) == "2001:db8::1"


def test_client_ip_cannot_be_spoofed_by_client_prefix(monkeypatch):
    """The client inserts its own entry; the proxy appends the real address at the end: the last one
    counts.
    """
    monkeypatch.setattr(config, "TRUST_PROXY", True)
    assert auth.client_ip(_request({"X-Forwarded-For": "1.2.3.4, 198.51.100.9"})) == "198.51.100.9"


def test_client_ip_falls_back_to_peer_for_missing_or_invalid_header(monkeypatch):
    monkeypatch.setattr(config, "TRUST_PROXY", True)
    assert auth.client_ip(_request({})) == "172.18.0.5"
    assert auth.client_ip(_request({"X-Forwarded-For": "nie-adres"})) == "172.18.0.5"
