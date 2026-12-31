"""Invite links (WS-03, WS-04): who makes them, expiry and revocation, the public side (answers that give away no
account, one-use confirmation, limits), what a pending member reaches and who decides about a request.
"""
import logging
import re
from datetime import timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app import accounts, config, digest, invites, logfilter, notify, security, worker
from app.models import (DEFAULT_WORKSPACE_ID, AuditEvent, AuthSession, Comment, LoginAttempt, Notification,
                        PasswordResetRequest, User, Workspace, WorkspaceInvite, WorkspaceMember, WorkspaceRegistration)
from app.timeutil import utcnow
from tests.conftest import login_client
from tests.helpers import JSON, PASSWORD, anon_csrf_headers, api_login, join, make_match, make_user

A, B = DEFAULT_WORKSPACE_ID, 2
NAME = "RC 2026/27"
NEW_PASSWORD = "nowe-haslo-98765"
SESSION = "/api/frontend/session"


@pytest.fixture()
def w(db, mailbox):
    """Workspace B with a coordinator, a coach and a referee; `boss` is a global administrator with no membership,
    `ref` of PZK only is the account that joins.
    """
    db.add(Workspace(id=B, name=NAME))
    db.commit()
    people = {}
    for key, roles in (("boss", ["admin"]), ("chief", []), ("coach", ["coach"]), ("member", ["referee"]),
                       ("ref", ["referee"])):
        people[key] = make_user(db, roles, email=f"{key}@example.com", name=f"Konto {key}")
        if key == "boss":
            join(db, people[key])
        elif key != "ref":
            join(db, people[key], B)
    db.get(Workspace, B).coordinator_id = people["chief"].id
    db.commit()
    db.expire_all()
    clients = {key: login_client(db, user) for key, user in people.items()}
    return SimpleNamespace(db=db, u=people, c=clients, mail=mailbox,
                           ids={key: user.id for key, user in people.items()})


def new_link(w, who="coach") -> str:
    """The token of a fresh link to workspace B."""
    r = w.c[who].post(f"/workspaces/{B}/invites")
    assert r.status_code == 201, r.text
    return r.json()["url"].rsplit("/", 1)[-1]


def page(w, who: str):
    w.db.expire_all()
    return w.c[who].get(f"/workspaces/{B}").json()


def ask(client, token, email="nowy@example.com", ip=None, **extra):
    headers = {**anon_csrf_headers(client), **({"X-Forwarded-For": ip} if ip else {})}
    return client.post(f"/join/{token}/email", data={"email": email, **extra}, headers=headers)


def confirm_path(message) -> str:
    text = message.get_body(("plain",)).get_content()
    return re.search(r"https://klipy\.example\.pl(/register/[\w-]+)", text).group(1)


def confirm(client, path, name="Nowa Osoba", password=NEW_PASSWORD, repeat=None, ip=None):
    headers = {**anon_csrf_headers(client), **({"X-Forwarded-For": ip} if ip else {})}
    return client.post(path, headers=headers, data={"name": name, "password": password,
                                                    "password2": password if repeat is None else repeat})


def membership(w, user_id: int, workspace_id: int = B):
    w.db.expire_all()
    member = w.db.get(WorkspaceMember, (workspace_id, user_id))
    return None if member is None else (member.status, member.roles)


def account(w, email="nowy@example.com"):
    w.db.expire_all()
    return w.db.scalar(select(User).where(User.email == email))


def join_link(w, who="ref", token=None):
    return w.c[who].post(f"/join/{token or new_link(w)}")


def age(w, minutes: float) -> None:
    w.db.expire_all()
    for row in w.db.scalars(select(PasswordResetRequest)):
        row.requested_at -= timedelta(minutes=minutes)
    w.db.commit()


def expire_links(w) -> None:
    w.db.expire_all()
    for invite in w.db.scalars(select(WorkspaceInvite)):
        invite.expires_at = utcnow() - timedelta(seconds=1)
    w.db.commit()


def bell(w, who: str) -> list[dict]:
    return [item for item in w.c[who].get("/notifications").json()["items"]
            if item["kind"] == "prośba o dołączenie do organizacji"]


@pytest.fixture()
def by_proxy(monkeypatch):
    monkeypatch.setattr(config, "TRUST_PROXY", True)


# ---------------------------------------------------------------------------------------------------------------
# WS-03: the links


@pytest.mark.parametrize("who", ["boss", "chief", "coach"])
def test_managers_create_list_and_revoke_links(w, who):
    token = new_link(w, who)
    listed = page(w, who)["invites"]
    assert len(listed) == 1 and listed[0]["creator"] == f"Konto {who}" and token not in str(page(w, who))
    stored = w.db.scalars(select(WorkspaceInvite)).one()
    assert stored.token_hash == security.hash_token(token) and token != stored.token_hash
    assert timedelta(days=7) - timedelta(minutes=1) < stored.expires_at - utcnow() <= timedelta(days=7)

    r = w.c[who].post(f"/workspaces/{B}/invites/{listed[0]['id']}/revoke")
    assert r.status_code == 200 and page(w, who)["invites"] == []


def test_others_cannot_manage_links_or_requests(w):
    join_link(w, token=new_link(w))
    invite_id, applicant = page(w, "coach")["invites"][0]["id"], w.ids["ref"]
    urls = (f"/workspaces/{B}/invites", f"/workspaces/{B}/invites/{invite_id}/revoke",
            f"/workspaces/{B}/requests/{applicant}/approve", f"/workspaces/{B}/requests/{applicant}/reject")
    for url in urls:
        assert w.c["member"].post(url).status_code == 403, url
        assert w.c["ref"].post(url).status_code == 404, url  # pending there: the workspace does not exist for them
    assert membership(w, applicant) == ("pending", {"referee"})
    assert len(w.db.scalars(select(WorkspaceInvite)).all()) == 1


def test_a_link_of_another_workspace_cannot_be_revoked_here(w):
    new_link(w)
    invite_id = page(w, "coach")["invites"][0]["id"]
    assert w.c["boss"].post(f"/workspaces/{A}/invites/{invite_id}/revoke").status_code == 404
    assert page(w, "coach")["invites"]


def test_a_link_serves_many_people(w):
    token = new_link(w)
    for email in ("a@example.com", "b@example.com"):
        client = login_client(w.db, make_user(w.db, ["referee"], email=email, name=email))
        assert client.post(f"/join/{token}").json()["membership"] == "pending"
    assert [r["email"] for r in page(w, "coach")["requests"]] == ["a@example.com", "b@example.com"]


@pytest.mark.parametrize("end", ["expire", "revoke"])
def test_an_expired_or_revoked_link_stops_everything_new_and_keeps_pending_requests(w, anon_client, end):
    token = new_link(w)
    assert join_link(w, token=token).status_code == 200
    assert ask(anon_client, token).status_code == 200
    path = confirm_path(w.mail[-1])
    assert anon_client.get(path, headers=JSON).status_code == 200
    if end == "expire":
        expire_links(w)
    else:
        w.c["chief"].post(f"/workspaces/{B}/invites/{page(w, 'chief')['invites'][0]['id']}/revoke")
        assert w.db.scalars(select(WorkspaceRegistration)).all() == []

    other = login_client(w.db, make_user(w.db, ["referee"], email="late@example.com", name="Spóźniony"))
    assert anon_client.get(f"/join/{token}", headers=JSON).status_code == 410
    assert other.post(f"/join/{token}").status_code == 410
    assert ask(anon_client, token, "inny@example.com").status_code == 410
    assert anon_client.get(path, headers=JSON).status_code == 410
    assert confirm(anon_client, path).status_code == 410
    assert account(w) is None and len(w.mail) == 1
    assert membership(w, w.ids["ref"]) == ("pending", {"referee"})
    assert page(w, "chief")["invites"] == [] and [r["id"] for r in page(w, "chief")["requests"]] == [w.ids["ref"]]


def test_a_link_revoked_after_the_form_was_checked_creates_no_account(w, anon_client):
    token = new_link(w)
    ask(anon_client, token)
    registration = invites.find_registration(w.db, confirm_path(w.mail[-1]).rsplit("/", 1)[-1])
    expire_links(w)
    with pytest.raises(invites.LinkGone):
        invites.complete_registration(w.db, registration, "Nowa", NEW_PASSWORD)
    assert account(w) is None


# ---------------------------------------------------------------------------------------------------------------
# WS-04: registration


def test_the_answer_gives_away_no_account(w, anon_client):
    make_user(w.db, ["referee"], email="off@example.com", active=False)
    token = new_link(w)
    answers = []
    for email, extra in (("nowy@example.com", {}), ("ref@example.com", {}), ("off@example.com", {}),
                         ("nowy@example.com", {}),  # within the cooldown of the address
                         ("trap@example.com", {"contact_url": "x"}), ("  REF@example.com ", {})):
        r = ask(anon_client, token, email, **extra)
        answers.append((r.status_code, r.json(), sorted(k for k in r.headers if k != "date")))
    assert len({repr(a) for a in answers}) == 1
    assert answers[0][:2] == (200, {"sent": True, "hours": config.REGISTRATION_HOURS})
    assert [(m["To"].addresses[0].addr_spec, m["Subject"]) for m in w.mail] == [
        ("nowy@example.com", "ref-clips — potwierdź adres e-mail"), ("ref@example.com", "ref-clips — masz już konto")]
    assert [r.email for r in w.db.scalars(select(WorkspaceRegistration))] == ["nowy@example.com"]


def test_nothing_exists_before_the_address_is_confirmed(w, anon_client):
    users, members = len(w.db.scalars(select(User)).all()), len(w.db.scalars(select(WorkspaceMember)).all())
    ask(anon_client, new_link(w))
    assert len(w.db.scalars(select(User)).all()) == users
    assert len(w.db.scalars(select(WorkspaceMember)).all()) == members
    assert not bell(w, "coach")


def test_the_mails_link_to_the_configured_address_and_never_carry_the_invite_token(w, anon_client):
    token = new_link(w)
    headers = {**anon_csrf_headers(anon_client), "Host": "evil.example", "X-Forwarded-Host": "evil.example"}
    anon_client.cookies.set(config.CSRF_COOKIE, headers["X-CSRF-Token"])
    for email in ("nowy@example.com", "ref@example.com"):
        assert anon_client.post(f"/join/{token}/email", data={"email": email}, headers=headers).status_code == 200
    assert len(w.mail) == 2
    for message in w.mail:
        for part in ("plain", "html"):
            body = message.get_body((part,)).get_content()
            assert token not in body and "evil.example" not in body and NAME in body
    assert "/register/" not in w.mail[1].get_body(("plain",)).get_content()


def test_registering_creates_an_account_with_a_pending_referee_membership(w, anon_client):
    ask(anon_client, new_link(w))
    path = confirm_path(w.mail[-1])
    assert anon_client.get(path, headers=JSON).json() == {"email": "nowy@example.com", "workspace": NAME}
    assert account(w) is None  # opening the link, as a mail scanner does, creates nothing

    assert confirm(anon_client, path, "  Nowa   Osoba ").status_code == 204
    user = account(w)
    assert (user.name, user.is_admin, user.is_active) == ("Nowa Osoba", False, True)
    assert membership(w, user.id) == ("pending", {"referee"}) and user.membership(A) is None
    assert w.db.scalars(select(WorkspaceRegistration)).all() == []
    assert api_login(anon_client, "nowy@example.com", NEW_PASSWORD).status_code == 200
    session = anon_client.get(SESSION).json()["user"]
    assert (session["workspaces"], session["workspace"], session["roles"], session["pending_workspaces"]) == (
        [], None, [], [NAME])


def test_a_confirmation_link_works_once(w, anon_client):
    ask(anon_client, new_link(w))
    path = confirm_path(w.mail[-1])
    registration = invites.find_registration(w.db, path.rsplit("/", 1)[-1])
    assert confirm(anon_client, path).status_code == 204
    assert confirm(anon_client, path, password="zupelnie-inne-haslo").status_code == 410
    assert anon_client.get(path, headers=JSON).status_code == 410
    with pytest.raises(invites.LinkGone):  # a second submit that had passed the check before the first one finished
        invites.complete_registration(w.db, registration, "Druga", NEW_PASSWORD)
    assert api_login(anon_client, "nowy@example.com", NEW_PASSWORD).status_code == 200


def test_a_confirmation_link_expires_and_a_newer_one_replaces_it(w, anon_client):
    token = new_link(w)
    ask(anon_client, token)
    first = confirm_path(w.mail[-1])
    age(w, config.JOIN_MAIL_COOLDOWN_MINUTES + 1)
    ask(anon_client, token)
    second = confirm_path(w.mail[-1])
    assert anon_client.get(first, headers=JSON).status_code == 410
    w.db.scalars(select(WorkspaceRegistration)).one().expires_at = utcnow() - timedelta(seconds=1)
    w.db.commit()
    assert confirm(anon_client, second).status_code == 410 and account(w) is None
    assert invites.prune_registrations(w.db) == 1


def test_the_worker_forgets_expired_registrations(w, anon_client):
    ask(anon_client, new_link(w))
    w.db.scalars(select(WorkspaceRegistration)).one().expires_at = utcnow() - timedelta(seconds=1)
    w.db.commit()
    worker.run_maintenance()
    w.db.expire_all()
    assert w.db.scalars(select(WorkspaceRegistration)).all() == []


@pytest.mark.parametrize(("fields", "message"), [
    ({"name": "  "}, "imię i nazwisko"), ({"name": "x" * 101}, "100"), ({"name": "a\x00b"}, "zwykłych znaków"),
    ({"password": "krótkie"}, "co najmniej"), ({"repeat": "cos-innego-123"}, "nie są takie same")])
def test_a_refused_form_keeps_the_link(w, anon_client, fields, message):
    ask(anon_client, new_link(w))
    path = confirm_path(w.mail[-1])
    r = confirm(anon_client, path, **fields)
    assert r.status_code == 422 and message in r.json()["detail"]
    assert account(w) is None and confirm(anon_client, path).status_code == 204


def test_an_account_made_in_the_meantime_is_not_touched(w, anon_client):
    ask(anon_client, new_link(w))
    path = confirm_path(w.mail[-1])
    made = make_user(w.db, ["referee"], email="nowy@example.com", name="Od administratora")
    r = confirm(anon_client, path)
    assert r.status_code == 409 and "Zaloguj się" in r.json()["detail"]
    assert account(w).name == "Od administratora" and membership(w, made.id) is None
    assert anon_client.get(path, headers=JSON).status_code == 410
    assert api_login(anon_client, "nowy@example.com", PASSWORD).status_code == 200


def test_registering_clears_the_login_throttle_of_the_address(w, anon_client):
    w.db.add_all([LoginAttempt(email="nowy@example.com", ip="9.9.9.9", attempted_at=utcnow()) for _ in range(5)])
    w.db.commit()
    ask(anon_client, new_link(w))
    assert confirm(anon_client, confirm_path(w.mail[-1])).status_code == 204
    assert api_login(anon_client, "nowy@example.com", NEW_PASSWORD).status_code == 200


@pytest.mark.parametrize("email", ["", "nikt", "a@b", "a,b@example.com", "<a@example.com>", "a@b.pl\nBcc: c@d.pl"])
def test_a_malformed_address_is_refused(w, anon_client, email):
    assert ask(anon_client, new_link(w), email).status_code == 422
    assert not w.mail


def test_without_mail_on_the_server_registration_says_so_for_every_address(w, anon_client, monkeypatch):
    monkeypatch.setattr(config, "MAIL_MODE", "")
    monkeypatch.setattr(config, "SMTP_HOST", "")
    token = new_link(w)
    for email in ("nowy@example.com", "ref@example.com"):
        assert ask(anon_client, token, email).status_code == 503


def test_public_forms_need_the_csrf_token(w, anon_client):
    token = new_link(w)
    ask(anon_client, token)
    path = confirm_path(w.mail[-1])
    assert anon_client.post(f"/join/{token}/email", data={"email": "x@example.com"}, headers=JSON).status_code == 403
    assert anon_client.post(path, data={"name": "N", "password": NEW_PASSWORD, "password2": NEW_PASSWORD},
                            headers=JSON).status_code == 403
    signed_in = login_client(w.db, w.u["ref"])
    del signed_in.headers["X-CSRF-Token"]
    assert signed_in.post(f"/join/{token}").status_code == 403
    assert anon_client.post(f"/join/{token}", headers=JSON).status_code == 401
    assert account(w) is None and membership(w, w.ids["ref"]) is None


def test_token_responses_are_not_cached_or_referred(w, anon_client):
    token = new_link(w)
    ask(anon_client, token)
    for url in (f"/join/{token}", confirm_path(w.mail[-1]), "/join/nie-ma-takiego"):
        r = anon_client.get(url, headers=JSON)
        assert r.headers["Cache-Control"] == "no-store" and r.headers["Referrer-Policy"] == "no-referrer", url


# ---------------------------------------------------------------------------------------------------------------
# Limits


def test_one_address_gets_one_mail_per_cooldown_and_a_few_per_hour_and_day(w, anon_client):
    token = new_link(w)
    for _ in range(2):
        assert ask(anon_client, token).status_code == 200
    assert len(w.mail) == 1
    for _ in range(5):
        age(w, config.JOIN_MAIL_COOLDOWN_MINUTES + 1)
        assert ask(anon_client, token).status_code == 200
    assert len(w.mail) == config.JOIN_MAIL_PER_ADDRESS_HOUR
    for _ in range(5):
        age(w, 61)
        assert ask(anon_client, token).status_code == 200
    assert len(w.mail) == config.JOIN_MAIL_PER_ADDRESS_DAY


def test_the_limit_per_client_refuses_every_address_alike(w, anon_client, by_proxy, monkeypatch):
    monkeypatch.setattr(config, "JOIN_IP_MAX_REQUESTS", 2)
    token = new_link(w)
    for n in range(2):
        assert ask(anon_client, token, f"o{n}@example.com", ip="1.1.1.1").status_code == 200
    refused = [ask(anon_client, token, email, ip="1.1.1.1") for email in ("nowy@example.com", "ref@example.com")]
    assert [r.status_code for r in refused] == [429, 429] and refused[0].json() == refused[1].json()
    assert refused[0].headers["Retry-After"] and len(w.mail) == 2
    assert ask(anon_client, token, ip="2.2.2.2").status_code == 200
    age(w, config.JOIN_IP_WINDOW_MINUTES + 1)
    assert ask(anon_client, token, "o9@example.com", ip="1.1.1.1").status_code == 200


@pytest.mark.parametrize(("setting", "minutes", "other_link"), [
    ("JOIN_MAIL_LINK_MAX_PER_HOUR", 61, True), ("JOIN_MAIL_LINK_MAX_PER_DAY", 25 * 60, True),
    ("JOIN_MAIL_GLOBAL_PER_HOUR", 61, False), ("JOIN_MAIL_GLOBAL_PER_DAY", 25 * 60, False)])
def test_the_mails_of_one_link_and_of_the_app_are_limited(w, anon_client, by_proxy, monkeypatch, setting, minutes,
                                                          other_link):
    monkeypatch.setattr(config, setting, 2)
    token, second = new_link(w), new_link(w)
    # A deactivated account gets no mail but counts, so the limit says nothing about accounts.
    make_user(w.db, ["referee"], email="off@example.com", active=False)
    for n, email in enumerate(("off@example.com", "o1@example.com")):
        assert ask(anon_client, token, email, ip=f"1.1.1.{n}").status_code == 200
    for n, email in enumerate(("o2@example.com", "ref@example.com", "off@example.com")):
        assert ask(anon_client, token, email, ip=f"2.2.2.{n}").status_code == 429, email
    assert len(w.mail) == 1
    assert (ask(anon_client, second, "o3@example.com", ip="3.3.3.3").status_code == 200) == other_link
    age(w, minutes)
    assert ask(anon_client, token, "o4@example.com", ip="4.4.4.4").status_code == 200


def test_unusable_links_are_counted_per_client(w, anon_client, by_proxy, monkeypatch):
    monkeypatch.setattr(config, "TOKEN_MISS_MAX", 3)
    token = new_link(w)
    headers = {**anon_csrf_headers(anon_client), "X-Forwarded-For": "1.1.1.1"}
    for url in ("/join/zly", "/register/zly", "/join/zly2"):
        assert anon_client.get(url, headers=headers).status_code == 410
    assert anon_client.get(f"/join/{token}", headers=headers).status_code == 429
    assert ask(anon_client, token, ip="1.1.1.1").status_code == 429
    assert ask(anon_client, token, ip="2.2.2.2").status_code == 200


def test_opening_pages_and_sending_the_account_form_are_limited(w, anon_client, by_proxy, monkeypatch):
    monkeypatch.setattr(config, "JOIN_VIEW_IP_MAX", 2)
    monkeypatch.setattr(config, "JOIN_IP_MAX_REQUESTS", 2)
    token = new_link(w)
    headers = {**JSON, "X-Forwarded-For": "1.1.1.1"}
    assert [anon_client.get(f"/join/{token}", headers=headers).status_code for _ in range(3)] == [200, 200, 429]
    ask(anon_client, token)
    path = confirm_path(w.mail[-1])
    statuses = [confirm(anon_client, path, repeat="inne", ip="3.3.3.3").status_code for _ in range(3)]
    assert statuses == [422, 422, 429]


def test_asking_again_after_a_rejection_is_limited_per_account(w, monkeypatch):
    monkeypatch.setattr(config, "JOIN_PER_ACCOUNT_HOUR", 2)
    token = new_link(w)
    for _ in range(2):
        assert join_link(w, token=token).status_code == 200
        w.c["coach"].post(f"/workspaces/{B}/requests/{w.ids['ref']}/reject")
    assert join_link(w, token=token).status_code == 429
    assert membership(w, w.ids["ref"]) is None
    age(w, 61)
    assert join_link(w, token=token).status_code == 200


@pytest.mark.parametrize("setting", ["JOIN_IP_MAX_REQUESTS", "JOIN_MAIL_LINK_MAX_PER_DAY"])
def test_joining_is_limited_per_client_and_per_link(w, monkeypatch, setting):
    monkeypatch.setattr(config, setting, 1)
    token = new_link(w)
    assert join_link(w, token=token).status_code == 200
    other = make_user(w.db, ["referee"], email="second@example.com", name="Drugi")
    assert login_client(w.db, other).post(f"/join/{token}").status_code == 429
    assert membership(w, other.id) is None
    assert join_link(w, token=token).json()["membership"] == "pending"  # asking twice costs nothing


# ---------------------------------------------------------------------------------------------------------------
# Joining with an account


def test_the_page_says_only_the_name_and_ones_own_state(w, anon_client):
    token = new_link(w)
    url = f"/join/{token}"
    assert anon_client.get(url, headers=JSON).json() == {"workspace": NAME, "membership": None}
    assert w.c["ref"].get(url).json() == {"workspace": NAME, "membership": None}
    w.c["ref"].post(url)
    assert w.c["ref"].get(url).json() == {"workspace": NAME, "membership": "pending"}
    assert w.c["member"].get(url).json() == {"workspace": NAME, "membership": "active"}


def test_joining_twice_changes_nothing_and_tells_the_managers_once(w):
    token = new_link(w)
    for _ in range(2):
        assert join_link(w, token=token).json() == {"workspace": NAME, "membership": "pending"}
    assert membership(w, w.ids["ref"]) == ("pending", {"referee"})
    assert [len(bell(w, who)) for who in ("boss", "chief", "coach", "member", "ref")] == [1, 1, 1, 0, 0]
    assert membership(w, w.ids["ref"], A) == ("active", {"referee"})


@pytest.mark.parametrize("who", ["chief", "coach", "member"])
def test_an_active_member_is_not_downgraded(w, who):
    before = membership(w, w.ids[who])
    assert join_link(w, who).json()["membership"] == "active"
    assert membership(w, w.ids[who]) == before and page(w, "chief")["requests"] == []


def test_a_deactivated_account_cannot_join(w):
    token = new_link(w)
    accounts.set_active(w.db, w.db.get(User, w.ids["ref"]), False)
    assert w.c["ref"].post(f"/join/{token}").status_code == 401
    assert api_login(w.c["ref"], "ref@example.com").status_code == 401
    assert membership(w, w.ids["ref"]) is None


# ---------------------------------------------------------------------------------------------------------------
# What a pending member reaches


def test_a_pending_member_learns_only_the_name_of_the_workspace(w):
    match = make_match(w.db, created_by=w.u["coach"])
    match.workspace_id = B
    match.level = "Liga tylko z B"
    w.db.commit()
    stranger = make_user(w.db, [], email="new@example.com", name="Nowy Konto")
    join(w.db, stranger)
    client = login_client(w.db, stranger)
    client.post(f"/join/{new_link(w)}")

    session = client.get(SESSION).json()["user"]
    assert session["pending_workspaces"] == [NAME] and session["workspaces"] == [] and not session["can_see_members"]
    assert client.post("/api/frontend/session/workspace", data={"workspace_id": str(B)}).status_code == 404
    for url in (f"/workspaces/{B}", f"/api/frontend/matches/{match.id}", f"/api/frontend/matches/{match.id}/workspace",
                f"/referees/{w.ids['coach']}"):
        assert client.get(url).status_code == 404, url
    seen = "".join(client.get(url).text for url in (
        "/api/frontend/matches", "/api/frontend/clips", "/notifications", "/groups", "/sets", "/self-assessments"))
    for hidden in ("Konto coach", "Konto member", "Konto chief", "Legia", "Liga tylko z B", NAME):
        assert hidden not in seen, hidden
    assert client.post("/matches", data={"date": "2026-10-28"}).status_code in (403, 422)


def test_a_pending_member_is_in_no_list_picker_digest_or_notification(w):
    join_link(w)
    applicant = w.db.get(User, w.ids["ref"])
    assert w.ids["ref"] not in {item["id"] for item in page(w, "coach")["items"]}
    people = w.c["coach"].get("/matches/new").text
    assert "Konto member" in people and "Konto ref" not in people
    match = make_match(w.db, officials=(("CC", applicant),))
    match.workspace_id = B
    w.db.commit()
    w.db.add(Comment(match_id=match.id, author_id=w.ids["coach"], body="tajny komentarz", workspace_id=B))
    w.db.commit()
    notify.comment_added(w.db, w.db.scalars(select(Comment)).one())
    w.db.commit()
    assert not w.db.scalars(select(Notification).where(Notification.recipient_id == applicant.id)).all()
    collected = digest.collect(w.db, applicant, None, utcnow() - timedelta(days=1), utcnow() + timedelta(seconds=1),
                               "https://klipy.example.pl")
    assert "tajny" not in str(collected) and NAME not in str(collected)


# ---------------------------------------------------------------------------------------------------------------
# The decision


@pytest.mark.parametrize("who", ["boss", "chief", "coach"])
def test_managers_approve_a_request(w, who):
    join_link(w)
    (request,) = page(w, who)["requests"]
    assert (request["name"], request["email"]) == ("Konto ref", "ref@example.com")
    r = w.c[who].post(f"/workspaces/{B}/requests/{w.ids['ref']}/approve")
    assert r.status_code == 200 and membership(w, w.ids["ref"]) == ("active", {"referee"})
    assert page(w, who)["requests"] == [] and not any(bell(w, key) for key in ("boss", "chief", "coach"))
    assert w.c["ref"].get(SESSION).json()["user"]["pending_workspaces"] == []
    assert w.c[who].post(f"/workspaces/{B}/requests/{w.ids['ref']}/approve").status_code == 404
    assert w.c[who].post(f"/workspaces/{B}/requests/{w.ids['ref']}/reject").status_code == 404
    assert membership(w, w.ids["ref"]) == ("active", {"referee"})


def test_a_rejected_request_leaves_the_account_without_the_membership(w):
    join_link(w)
    r = w.c["coach"].post(f"/workspaces/{B}/requests/{w.ids['ref']}/reject")
    assert r.status_code == 200 and membership(w, w.ids["ref"]) is None
    assert membership(w, w.ids["ref"], A) == ("active", {"referee"}) and account(w, "ref@example.com").is_active
    assert not bell(w, "chief")


def test_a_request_of_a_deactivated_account_can_only_be_rejected(w):
    join_link(w)
    accounts.set_active(w.db, w.db.get(User, w.ids["ref"]), False)
    assert page(w, "coach")["requests"][0]["active"] is False
    assert w.c["coach"].post(f"/workspaces/{B}/requests/{w.ids['ref']}/approve").status_code == 422
    assert membership(w, w.ids["ref"]) == ("pending", {"referee"})
    assert w.c["coach"].post(f"/workspaces/{B}/requests/{w.ids['ref']}/reject").status_code == 200


def test_a_decision_made_twice_at_once_applies_once(w):
    join_link(w)
    workspace, applicant = w.db.get(Workspace, B), w.db.get(User, w.ids["ref"])
    invites.approve(w.db, workspace, applicant)
    with pytest.raises(invites.JoinError):
        invites.reject(w.db, workspace, applicant)
    assert membership(w, w.ids["ref"]) == ("active", {"referee"})


def test_no_other_path_activates_or_extends_a_pending_membership(w):
    join_link(w)
    pending, user_id = ("pending", {"referee"}), str(w.ids["ref"])
    r = w.c["boss"].post(f"/workspaces/{B}/members", data={"user_id": user_id})
    assert r.status_code == 422 and "czeka na zatwierdzenie" in r.json()["detail"]
    r = w.c["boss"].post(f"/workspaces/{B}/coordinator", data={"user_id": user_id})
    assert r.status_code == 422
    for action in ("coach", "referee", "remove"):
        r = w.c["boss"].post(f"/workspaces/{B}/members/{user_id}/{action}", data={"active": "1"})
        assert r.status_code == 404, action
    options = page(w, "boss")["accounts"]
    assert all(user_id not in [o["value"] for o in options[key]] for key in ("add", "coordinator"))

    # the account page of an administrator whose own workspace is that one
    boss = w.db.get(User, w.ids["boss"])
    join(w.db, boss, B)
    client = login_client(w.db, boss)
    row = next(u for u in client.get("/admin/users").json()["items"] if u["id"] == w.ids["ref"])
    assert row["roles"] == []
    r = client.post(f"/admin/users/{user_id}/roles", data={"roles": ["coach", "referee"]})
    assert r.status_code == 422
    assert membership(w, w.ids["ref"]) == pending
    w.db.expire_all()
    assert w.db.get(Workspace, B).coordinator_id == w.ids["chief"]


def test_a_coach_who_lost_the_role_sees_no_request_notifications(w):
    join_link(w)
    (item,) = bell(w, "coach")
    assert (item["actor"], item["context"]) == ("Konto ref", NAME)
    assert w.c["coach"].post(f"/notifications/{item['id']}/open").json() == {"target": f"/workspaces/{B}"}
    w.db.get(User, w.ids["coach"]).set_member_roles(B, {"referee"})
    w.db.commit()
    assert not bell(w, "coach")
    assert w.c["coach"].post(f"/notifications/{item['id']}/open").status_code == 404


def test_opening_the_members_page_reads_the_request_notifications(w):
    join_link(w)
    assert w.c["chief"].get("/notifications/bell").json() == {"unread": 1}
    page(w, "chief")
    assert w.c["chief"].get("/notifications/bell").json() == {"unread": 0}
    assert w.c["coach"].get("/notifications/bell").json() == {"unread": 1}


# ---------------------------------------------------------------------------------------------------------------
# Traces


def test_no_token_reaches_the_audit_log_or_the_logs(w, anon_client, caplog):
    caplog.set_level(logging.DEBUG)
    token = new_link(w)
    ask(anon_client, token)
    ask(anon_client, token, "ref@example.com")
    path = confirm_path(w.mail[0])
    confirm(anon_client, path)
    join_link(w, token=token)
    ours = [r.getMessage() for r in caplog.records if r.name in ("invites", "audit", "password_reset", "mail")]
    events = list(w.db.scalars(select(AuditEvent)))
    assert {e.action for e in events} >= {"workspace.invite_create", "auth.registration_request", "auth.register",
                                          "workspace.join_request"}
    recorded = "".join(ours) + "".join(f"{e.label}{e.target}{e.user_label}" for e in events)
    assert token not in recorded and path.rsplit("/", 1)[-1] not in recorded
    assert "nowy@example.com" not in "".join(ours)
    for url in (f"/join/{token}", f"/join/{token}/email", path):
        assert logfilter.redact(f'"GET {url} HTTP/1.1"').count("[ukryty]") == 1
        assert token not in logfilter.redact(url) and path.rsplit("/", 1)[-1] not in logfilter.redact(url)


def test_the_counters_hold_no_address(w, anon_client):
    ask(anon_client, new_link(w))
    for row in w.db.scalars(select(PasswordResetRequest)):
        assert "@" not in row.email_key


def test_sessions_of_an_existing_account_survive_a_registration_attempt(w, anon_client):
    ask(anon_client, new_link(w), "ref@example.com")
    assert w.db.scalars(select(AuthSession).where(AuthSession.user_id == w.ids["ref"])).all()
    assert w.c["ref"].get(SESSION).status_code == 200
