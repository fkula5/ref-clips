"""Sign-in, sign-out, password reset, account invitations and notification settings on the Vue host. The server
has one client address for the whole run, so the reset requests here stay few (the per-IP limit is 5 per 15
minutes) and the new accounts are their own instead of the shared ones.
"""
import re
from email import message_from_bytes, policy

import pytest
from playwright.sync_api import expect

from app import accounts
from app.models import DEFAULT_WORKSPACE_ID
from tests.e2e.conftest import vue_login
from tests.e2e.support import PASSWORD, USERS, wait_until


@pytest.fixture(autouse=True)
def _anonymous_session_probe(vue_ui):
    vue_ui.allow(r"status of 401")  # the app asks for its session first; for a visitor that is a 401 by design


def mailed_link(server, before: int, path: str) -> tuple[str, str]:
    """The recipient and the first `path` link of the one message that arrived after `before` messages."""
    files = server.outbox()
    assert len(files) == before + 1
    message = message_from_bytes(files[-1].read_bytes(), policy=policy.default)
    body = message.get_body(("plain",)).get_content()
    return message["To"].addresses[0].addr_spec, re.search(rf"https?://\S+{path}/[\w-]+", body).group(0)


def test_wrong_password_shows_a_message_and_keeps_the_email(vue_ui):
    page = vue_ui.page()
    vue_login(page, "admin@example.com", "zle-haslo-12345")
    expect(page.get_by_role("alert").filter(has_text="Nieprawidłowy")).to_have_text("Nieprawidłowy e-mail lub hasło.")
    expect(page).to_have_url(re.compile(r"/auth/login$"))
    expect(page.get_by_label("Adres e-mail")).to_have_value("admin@example.com")


def test_login_and_logout_return_to_the_login_page_and_guard_the_app(vue_ui):
    page = vue_ui.page()
    vue_login(page, USERS["second"][0])
    expect(page).to_have_url(re.compile(r"/matches$"))
    expect(page.locator(".header-name")).to_have_text("Ula Druga")
    expect(page.get_by_role("link", name="Administracja")).to_have_count(0)  # a referee has no admin panel

    page.get_by_role("button", name="Wyloguj się").click()
    expect(page).to_have_url(re.compile(r"/auth/login$"))
    page.goto("/matches")
    expect(page).to_have_url(re.compile(r"/auth/login\?next=/matches$"))
    page.reload()  # the cookie really is gone, not just the client state
    expect(page.get_by_role("heading", name="Zaloguj się")).to_be_visible()


def test_next_redirect_after_login(vue_ui):
    page = vue_ui.page()
    page.goto("/clips")
    expect(page).to_have_url(re.compile(r"/auth/login\?next=/clips$"))
    page.get_by_label("Adres e-mail").fill(USERS["referee"][0])
    page.get_by_label("Hasło", exact=True).fill(PASSWORD)
    page.get_by_role("button", name="Zaloguj się").click()
    expect(page).to_have_url(re.compile(r"/clips$"))
    expect(page.get_by_role("heading", name="Klipy", exact=True)).to_be_visible()


def test_next_does_not_redirect_to_a_foreign_domain(vue_ui):
    page = vue_ui.page()
    page.goto("/auth/login?next=//evil.example.com/")
    page.get_by_label("Adres e-mail").fill(USERS["referee"][0])
    page.get_by_label("Hasło", exact=True).fill(PASSWORD)
    page.get_by_role("button", name="Zaloguj się").click()
    expect(page).to_have_url(vue_ui.server.base_url + "/matches")


def test_a_logged_in_user_is_sent_away_from_the_login_page(vue_ui):
    page = vue_ui.page("referee")
    page.goto("/auth/login")
    expect(page).to_have_url(re.compile(r"/matches$"))


def test_login_page_links_to_the_reset_form_and_back(vue_ui):
    page = vue_ui.page()
    page.goto("/auth/login")
    page.get_by_role("link", name="Nie pamiętasz hasła?").click()
    expect(page).to_have_url(re.compile(r"/auth/reset$"))
    expect(page.get_by_role("heading", name="Odzyskaj hasło")).to_be_visible()
    assert page.get_by_label("Nie wypełniaj").bounding_box()["x"] < 0  # the honeypot is out of sight
    page.get_by_role("link", name="Wróć do logowania").click()
    expect(page).to_have_url(re.compile(r"/auth/login$"))


def test_an_unknown_address_gets_the_neutral_message_and_no_mail(vue_ui, vue_server):
    before = len(vue_server.outbox())
    page = vue_ui.page()
    page.goto("/auth/reset")
    page.get_by_label("Adres e-mail").fill("nikt-taki@example.com")
    page.get_by_role("button", name="Wyślij link").click()
    expect(page.get_by_role("status")).to_contain_text("Jeśli konto o podanym adresie istnieje")
    expect(page.get_by_label("Adres e-mail")).to_have_count(0)
    page.wait_for_timeout(500)  # the mail would be sent in the background after the response
    assert len(vue_server.outbox()) == before


def test_mailed_link_sets_a_new_password_and_it_works_once(vue_ui, vue_server):
    email = "zapomniane@example.com"
    with vue_server.db() as db:
        accounts.create_user(db, email=email, name="Zofia Zapominalska", roles=["referee"], password=PASSWORD,
                             workspace_id=DEFAULT_WORKSPACE_ID)
    before = len(vue_server.outbox())
    page = vue_ui.page()
    page.goto("/auth/reset")
    page.get_by_label("Adres e-mail").fill(email)
    page.get_by_role("button", name="Wyślij link").click()
    expect(page.get_by_role("status")).to_contain_text("link do ustawienia hasła został wysłany")
    expect(page.get_by_role("status")).to_contain_text("60 minut")

    wait_until(page, lambda: len(vue_server.outbox()) > before, message="mail z linkiem nie dotarł")  # sent in the background
    recipient, link = mailed_link(vue_server, before, "/set-password")
    assert recipient == email and link.startswith(vue_server.base_url)

    page.goto(link)
    expect(page.get_by_role("heading", name="Ustaw hasło")).to_be_visible()
    expect(page.get_by_text("Zofia Zapominalska")).to_be_visible()
    page.get_by_label("Nowe hasło").fill("Nowe-haslo-98765")
    page.get_by_label("Powtórz hasło").fill("Nowe-haslo-98765")
    page.get_by_role("button", name="Zapisz hasło").click()
    expect(page).to_have_url(re.compile(r"/auth/login\?password=saved$"))
    expect(page.get_by_role("status")).to_have_text("Hasło zapisane. Możesz się zalogować.")

    page.get_by_label("Adres e-mail").fill(email)
    page.get_by_label("Hasło", exact=True).fill("Nowe-haslo-98765")
    page.get_by_role("button", name="Zaloguj się").click()
    expect(page).to_have_url(re.compile(r"/matches$"))
    expect(page.locator(".header-name")).to_have_text("Zofia Zapominalska")

    vue_ui.allow(r"status of 410")
    again = vue_ui.page()
    again.goto(link)
    expect(again.get_by_role("alert")).to_be_visible()
    expect(again.get_by_label("Nowe hasło")).to_have_count(0)


def test_invited_account_is_activated_from_the_link_and_the_link_dies(vue_ui, vue_server):
    admin = vue_ui.page("admin")
    admin.goto("/admin/users")
    form = admin.locator("form").filter(has_text="Utwórz konto i link")
    form.get_by_label("Imię i nazwisko").fill("Nowy Sędzia")
    form.get_by_label("E-mail").fill("nowy.sedzia@example.com")
    form.get_by_role("button", name="Utwórz konto i link").click()
    link_box = admin.get_by_label("Skopiuj link do ustawienia hasła")
    expect(link_box).to_be_visible()
    invite_url = link_box.input_value()
    assert "/set-password/" in invite_url
    expect(admin.locator(".q-item", has_text="nowy.sedzia@example.com")).to_contain_text("Aktywne")
    assert vue_server.user_by_email("nowy.sedzia@example.com") is not None

    guest = vue_ui.page()
    guest.goto(invite_url)
    expect(guest.get_by_text("nowy.sedzia@example.com")).to_be_visible()
    guest.get_by_label("Nowe hasło").fill(PASSWORD)
    guest.get_by_label("Powtórz hasło").fill(PASSWORD + "x")
    guest.get_by_role("button", name="Zapisz hasło").click()
    expect(guest.get_by_text("Hasła muszą być takie same.")).to_be_visible()  # checked before anything is sent
    guest.get_by_label("Powtórz hasło").fill(PASSWORD)
    guest.get_by_role("button", name="Zapisz hasło").click()
    expect(guest).to_have_url(re.compile(r"/auth/login\?password=saved$"))

    vue_login(guest, "nowy.sedzia@example.com")
    expect(guest).to_have_url(re.compile(r"/matches$"))
    expect(guest.locator(".header-name")).to_have_text("Nowy Sędzia")
    expect(guest.get_by_role("link", name="Dodaj mecz")).to_be_visible()
    expect(guest.get_by_role("link", name="Administracja")).to_have_count(0)

    token = invite_url.rsplit("/", 1)[-1]
    assert token not in (vue_server.logs / "server.log").read_text(errors="replace")

    vue_ui.allow(r"status of 410")
    again = vue_ui.page()
    again.goto(invite_url)
    expect(again.get_by_role("alert")).to_contain_text("Link")
    expect(again.get_by_label("Nowe hasło")).to_have_count(0)


def test_notification_toggles_persist_and_follow_the_role(vue_ui):
    page = vue_ui.page("referee")
    page.goto("/notifications")
    page.get_by_role("link", name="Ustawienia").click()
    expect(page).to_have_url(re.compile(r"/notifications/settings$"))
    expect(page.get_by_role("heading", name="Ustawienia powiadomień")).to_be_visible()
    digest = page.get_by_role("switch", name="Wysyłaj codzienne podsumowanie e-mailem")
    comments = page.get_by_role("checkbox", name="Komentarze i oceny dotyczące mnie")
    sheets = page.get_by_role("checkbox", name="Opublikowane arkusze oceny moich meczów")
    group = page.get_by_role("checkbox", name="Dodanie mnie do grupy")
    expect(digest).to_be_checked()
    expect(comments).to_be_checked()
    expect(sheets).to_be_checked()
    expect(page.get_by_role("checkbox", name="Nowe mecze sędziów z moich grup")).to_have_count(0)  # not a coach
    expect(page.get_by_role("button", name="Wyślij mi testowe podsumowanie")).to_have_count(0)

    group.uncheck()
    sheets.uncheck()
    page.get_by_role("button", name="Zapisz ustawienia").click()
    expect(page.get_by_role("status")).to_have_text("Zapisano ustawienia powiadomień.")
    page.reload()
    expect(group).not_to_be_checked()
    expect(sheets).not_to_be_checked()
    expect(comments).to_be_checked()

    digest.uncheck()
    group.check()
    sheets.check()
    page.get_by_role("button", name="Zapisz ustawienia").click()
    expect(page.get_by_role("status")).to_be_visible()
    page.reload()
    expect(digest).not_to_be_checked()
    expect(group).to_be_checked()
    digest.check()  # leave the shared server as it was
    page.get_by_role("button", name="Zapisz ustawienia").click()
    expect(page.get_by_role("status")).to_be_visible()

    coach = vue_ui.page("coach")
    coach.goto("/notifications/settings")
    expect(coach.get_by_role("checkbox", name="Nowe mecze sędziów z moich grup")).to_be_checked()


def test_unsubscribe_link_from_the_test_mail_switches_the_digest_off_after_a_click(vue_ui, vue_server):
    vue_ui.allow(r"status of 404")  # the wrong token below
    admin = vue_ui.page("admin")
    admin.goto("/notifications/settings")
    before = len(vue_server.outbox())
    admin.get_by_role("button", name="Wyślij mi testowe podsumowanie").click()
    expect(admin.get_by_role("status")).to_contain_text(f"Wysłano wiadomość testową na adres {USERS['admin'][0]}")
    raw = vue_server.outbox()[-1].read_bytes()
    assert b"Subject: [TEST] ref-clips" in raw and b"List-Unsubscribe-Post: List-Unsubscribe=One-Click" in raw
    _recipient, link = mailed_link(vue_server, before, "/unsubscribe")

    guest = vue_ui.page()
    guest.goto(link)
    button = guest.get_by_role("button", name="Wypisz z podsumowań")
    expect(button).to_be_visible()
    assert vue_server.email_preference("admin").digest_enabled is True  # opening the link changes nothing
    button.click()
    expect(guest.get_by_role("status")).to_have_text("Podsumowania e-mail są wyłączone.")
    assert vue_server.email_preference("admin").digest_enabled is False
    guest.reload()
    expect(guest.get_by_text("Podsumowania e-mail są wyłączone.")).to_be_visible()

    bad = vue_ui.page()
    bad.goto("/unsubscribe/" + "A" * 43)
    expect(bad.get_by_role("alert")).to_have_text("Ten link jest nieprawidłowy.")

    admin.reload()
    digest = admin.get_by_role("switch", name="Wysyłaj codzienne podsumowanie e-mailem")
    expect(digest).not_to_be_checked()
    digest.check()
    admin.get_by_role("button", name="Zapisz ustawienia").click()
    expect(admin.get_by_role("status")).to_have_text("Zapisano ustawienia powiadomień.")
