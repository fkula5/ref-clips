"""JSON branches of the password routes the Vue interface calls (`Accept: application/json`)."""
import re

import pytest
from sqlalchemy import select

from app import config
from app.models import Invite, PasswordResetRequest
from tests.helpers import PASSWORD, make_user
from tests.test_auth import do_login

JSON = {"Accept": "application/json"}
NEW_PASSWORD = "nowe-haslo-98765"


def csrf_headers(client):
    token = client.get("/api/frontend/csrf").json()["csrf_token"]
    return {**JSON, "X-CSRF-Token": token}


def forgot(client, email, **extra):
    return client.post("/forgot-password", data={"email": email, **extra}, headers=csrf_headers(client))


def link_in(message) -> str:
    return re.search(r"https://klipy\.example\.pl(/set-password/[\w-]+)", message.get_body(("plain",)).get_content()).group(1)


def test_forgot_password_json_is_neutral_for_known_unknown_and_inactive_accounts(anon_client, db, mailbox):
    make_user(db, email="jan@example.com")
    make_user(db, email="off@example.com", active=False)
    answers = []
    for email in ("jan@example.com", "nikt@example.com", "off@example.com"):
        r = forgot(anon_client, email)
        answers.append((r.status_code, r.json(), r.headers["cache-control"], r.headers["content-type"]))
        for row in db.scalars(select(PasswordResetRequest)):
            row.requested_at = row.requested_at.replace(year=2000)
        db.commit()
    assert len(set(repr(a) for a in answers)) == 1
    assert answers[0][:2] == (200, {"sent": True, "minutes": config.PASSWORD_RESET_MINUTES})
    assert [m["To"].addresses[0].addr_spec for m in mailbox] == ["jan@example.com"]


def test_forgot_password_json_honeypot_looks_the_same_and_sends_nothing(anon_client, db, mailbox):
    make_user(db, email="jan@example.com")
    r = forgot(anon_client, "jan@example.com", contact_url="http://spam.example")
    assert r.status_code == 200 and r.json()["sent"] is True
    assert mailbox == [] and db.query(PasswordResetRequest).count() == 0


@pytest.mark.parametrize("email", ["", "bez-malpy", "a@b", "x" * 300 + "@example.com"])
def test_forgot_password_json_rejects_a_malformed_address_without_recording_it(anon_client, db, mailbox, email):
    r = forgot(anon_client, email)
    assert r.status_code == 422 and r.json() == {"detail": "Podaj poprawny adres e-mail."}
    assert mailbox == [] and db.query(PasswordResetRequest).count() == 0


def test_forgot_password_json_needs_the_csrf_token(anon_client, db, mailbox):
    make_user(db, email="jan@example.com")
    assert anon_client.post("/forgot-password", data={"email": "jan@example.com"}, headers=JSON).status_code == 403
    assert mailbox == []


def test_forgot_password_json_per_ip_limit_is_the_same_for_every_address(anon_client, db, mailbox):
    make_user(db, email="jan@example.com")
    statuses = []
    for i in range(config.RESET_IP_MAX_REQUESTS + 2):
        email = "jan@example.com" if i % 2 else f"nikt{i}@example.com"
        r = forgot(anon_client, email)
        statuses.append((r.status_code, r.json().get("detail")))
    assert statuses[0][0] == 200
    limited = [s for s in statuses if s[0] == 429]
    assert limited and len({d for _, d in limited}) == 1
    assert r.headers.get("retry-after") == str(config.RESET_IP_WINDOW_MINUTES * 60)


def reset_link(anon_client, db, mailbox):
    make_user(db, email="jan@example.com")
    assert forgot(anon_client, "jan@example.com").status_code == 200
    return link_in(mailbox[0])


def test_set_password_json_describes_the_link_without_leaking_more(anon_client, db, mailbox):
    path = reset_link(anon_client, db, mailbox)
    r = anon_client.get(path, headers=JSON)
    assert r.status_code == 200
    assert set(r.json()) == {"email", "name", "purpose"} and r.json()["email"] == "jan@example.com"
    assert r.headers["referrer-policy"] == "no-referrer" and r.headers["cache-control"] == "no-store"
    assert "token" not in r.text and "hash" not in r.text


def test_set_password_json_sets_the_password_once(anon_client, db, mailbox):
    path = reset_link(anon_client, db, mailbox)
    headers = csrf_headers(anon_client)
    mismatch = anon_client.post(path, data={"password": NEW_PASSWORD, "password2": "inne-haslo-12345"}, headers=headers)
    assert mismatch.status_code == 422 and mismatch.json() == {"detail": "Hasła nie są takie same."}
    short = anon_client.post(path, data={"password": "krotkie", "password2": "krotkie"}, headers=headers)
    assert short.status_code == 422 and isinstance(short.json()["detail"], str)
    assert db.scalar(select(Invite)).used_at is None

    assert anon_client.post(path, data={"password": NEW_PASSWORD, "password2": NEW_PASSWORD}, headers=JSON).status_code == 403
    done = anon_client.post(path, data={"password": NEW_PASSWORD, "password2": NEW_PASSWORD}, headers=headers)
    assert done.status_code == 204 and done.content == b""
    assert done.headers["cache-control"] == "no-store" and done.headers["referrer-policy"] == "no-referrer"
    assert do_login(anon_client, "jan@example.com", NEW_PASSWORD).status_code == 303
    assert do_login(anon_client, "jan@example.com", PASSWORD).status_code == 401

    again = anon_client.post(path, data={"password": "inne-haslo-12345", "password2": "inne-haslo-12345"}, headers=headers)
    assert again.status_code == 410 and "detail" in again.json()
    assert anon_client.get(path, headers=JSON).status_code == 410


def test_set_password_json_unknown_token_is_gone_and_counted(anon_client, db):
    r = anon_client.get("/set-password/nie-ma-takiego-linku", headers=JSON)
    assert r.status_code == 410 and set(r.json()) == {"detail"}
    for _ in range(config.TOKEN_MISS_MAX + 1):
        r = anon_client.get("/set-password/inny-nieistniejacy", headers=JSON)
    assert r.status_code == 429 and r.headers["retry-after"] == str(config.TOKEN_MISS_WINDOW_MINUTES * 60)


def test_vue_login_keeps_the_login_throttle(anon_client, db):
    user = make_user(db, email="jan@example.com")
    for _ in range(config.LOGIN_MAX_ATTEMPTS):
        headers = csrf_headers(anon_client)
        anon_client.post("/api/frontend/login", data={"email": user.email, "password": "zle-haslo-123"}, headers=headers)
    r = anon_client.post("/api/frontend/login", data={"email": user.email, "password": PASSWORD},
                         headers=csrf_headers(anon_client))
    assert r.status_code == 429
