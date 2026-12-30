"""Invite links in the Vue interface: stories WS-03 and WS-04, on a server of their own, because a second workspace
changes the menu of everybody else's tests.
"""
import re
import shutil
import tempfile
from datetime import timedelta
from email import message_from_bytes, policy
from pathlib import Path

import pytest
from playwright.sync_api import Page, expect

from app.models import Match, User, Workspace, WorkspaceInvite, WorkspaceMember
from app.timeutil import utcnow
from tests.e2e.conftest import UI, VUE_DIST, vue_login
from tests.e2e.support import PASSWORD, USERS, Server, overflow

NEW_PASSWORD = "nowe-haslo-98765"


@pytest.fixture(scope="module")
def vue_server(sample_video):
    workdir = Path(tempfile.mkdtemp(prefix="refclips-e2e-inv-"))
    server = Server(workdir, sample_video, VUE_DIST)
    try:
        server.start()
        yield server
    finally:
        server.stop()
        shutil.rmtree(workdir, ignore_errors=True)


@pytest.fixture()
def vue_ui(browser, vue_server):
    helper = UI(browser, vue_server, {})
    helper.allow(r"status of 401 .*/api/frontend/session")  # a visitor, and every sign-in, starts signed out
    yield helper
    helper.close()


def signed_in(vue_ui, who: str, *, mobile: bool = False) -> Page:
    page = vue_ui.page(mobile=mobile)
    vue_login(page, USERS[who][0])
    page.wait_for_url("**/matches")
    return page


def make_workspace(vue_server, name: str, team: str) -> int:
    """With `coach` as its coordinator and one match of its own."""
    match_id = vue_server.make_match(team_a=team, team_b=f"Rywal {team}")
    with vue_server.db() as db:
        workspace = Workspace(name=name)
        db.add(workspace)
        db.commit()
        db.get(User, vue_server.users["coach"]).set_member_roles(workspace.id, set())
        workspace.coordinator_id = vue_server.users["coach"]
        db.get(Match, match_id).workspace_id = workspace.id
        db.commit()
        return workspace.id


def members_page(page: Page, workspace_id: int, name: str) -> None:
    page.goto(f"/workspaces/{workspace_id}")
    expect(page.get_by_role("heading", name=name)).to_be_visible()


def create_link(page: Page) -> str:
    links = page.get_by_role("region", name="Linki z zaproszeniem")
    links.get_by_role("button", name="Utwórz link").click()
    field = links.get_by_label("Link z zaproszeniem", exact=True)
    expect(field).to_have_value(re.compile(r"/join/[\w-]{20,}$"))
    return field.input_value()


def ask_for_an_account(page: Page, email: str) -> None:
    page.get_by_label("E-mail nowego konta").fill(email)
    page.get_by_role("button", name="Wyślij link").click()
    expect(page.get_by_role("status")).to_contain_text("Wysłaliśmy wiadomość z dalszymi krokami")


def next_mail(page: Page, vue_server, before: int) -> tuple[str, str]:
    """Recipient and plain text of the message sent in the background."""
    for _ in range(100):
        if len(vue_server.outbox()) > before:
            break
        page.wait_for_timeout(100)
    (path,) = vue_server.outbox()[before:]
    message = message_from_bytes(path.read_bytes(), policy=policy.default)
    return message["To"].addresses[0].addr_spec, message.get_body(("plain",)).get_content()


def status_of(vue_server, workspace_id: int, email: str) -> str | None:
    with vue_server.db() as db:
        user = vue_server.user_by_email(email)
        member = db.get(WorkspaceMember, (workspace_id, user.id)) if user else None
        return member.status if member else None


def no_overflow(page: Page) -> None:
    page.wait_for_load_state("networkidle")
    result = overflow(page)
    assert result["scroll"] <= result["client"] and not result["bad"], (page.url, result)


def test_from_a_link_to_an_approved_member(vue_ui, vue_server):
    name, email = "Kurs 2027", "nowa.osoba@example.com"
    workspace_id = make_workspace(vue_server, name, "Zeta")

    # WS-03: the coordinator creates a link
    chief = signed_in(vue_ui, "coach")
    members_page(chief, workspace_id, name)
    link = create_link(chief)
    assert link.startswith(vue_server.base_url)
    chief.reload()
    expect(chief.get_by_role("list", name="Aktywne linki")).to_contain_text("utworzył(a): Cezary Trener")
    expect(chief.get_by_label("Link z zaproszeniem", exact=True)).to_have_count(0)  # shown only once

    # WS-04: a person without an account
    visitor = vue_ui.page()
    visitor.goto(link)
    expect(visitor.get_by_text(name)).to_be_visible()
    expect(visitor.get_by_text("Zeta")).to_have_count(0)
    before = len(vue_server.outbox())
    ask_for_an_account(visitor, email)
    recipient, body = next_mail(visitor, vue_server, before)
    assert recipient == email and name in body
    assert vue_server.user_by_email(email) is None
    visitor.goto(re.search(r"https?://\S+/register/[\w-]+", body).group(0))
    expect(visitor.get_by_role("heading", name="Załóż konto")).to_be_visible()
    visitor.get_by_label("Imię i nazwisko").fill("Nowa Osoba")
    visitor.get_by_label("Hasło", exact=True).fill(NEW_PASSWORD)
    visitor.get_by_label("Powtórz hasło").fill(NEW_PASSWORD)
    visitor.get_by_role("button", name="Załóż konto").click()
    expect(visitor.get_by_role("status")).to_contain_text("Konto utworzone")
    visitor.get_by_label("Adres e-mail").fill(email)
    visitor.get_by_label("Hasło", exact=True).fill(NEW_PASSWORD)
    visitor.get_by_role("button", name="Zaloguj się").click()
    expect(visitor.get_by_role("heading", name="Czekasz na zatwierdzenie")).to_be_visible()
    expect(visitor.get_by_text(f"„{name}”")).to_be_visible()
    expect(visitor.get_by_text("Zeta")).to_have_count(0)
    expect(visitor.get_by_role("link", name="Klipy")).to_have_count(0)
    assert status_of(vue_server, workspace_id, email) == "pending"

    # WS-04: a person with an account signs in on the page and joins
    existing = vue_ui.page()
    existing.goto(link)
    existing.get_by_label("Adres e-mail").fill(USERS["referee"][0])
    existing.get_by_label("Hasło", exact=True).fill(PASSWORD)
    existing.get_by_role("button", name="Zaloguj się").click()
    existing.get_by_role("button", name="Dołącz").click()
    expect(existing.get_by_role("status")).to_contain_text("czeka na zatwierdzenie")
    existing.goto("/matches")
    expect(existing.get_by_role("status").filter(has_text=name)).to_contain_text("Czekasz na zatwierdzenie")
    expect(existing.get_by_text("Rywal Zeta")).to_have_count(0)

    # the decision, reached from the notification
    chief.goto("/notifications")
    note = chief.locator(".q-item").filter(has_text="Nowa Osoba")
    expect(note).to_contain_text("prośba o dołączenie do organizacji")
    note.get_by_role("button", name="Otwórz").click()
    expect(chief).to_have_url(re.compile(rf"/workspaces/{workspace_id}$"))
    requests = chief.get_by_role("region", name="Prośby o dołączenie")
    expect(requests).to_contain_text(email)
    requests.locator(".q-item").filter(has_text="Nowa Osoba").get_by_role("button", name="Zatwierdź").click()
    expect(chief.get_by_role("status").filter(has_text="Przyjęto do organizacji: Nowa Osoba.")).to_be_visible()
    requests.locator(".q-item").filter(has_text="Roman Sędzia").get_by_role("button", name="Odrzuć").click()
    chief.get_by_role("dialog").get_by_role("button", name="Odrzuć").click()
    expect(chief.get_by_role("status").filter(has_text="Odrzucono prośbę: Roman Sędzia.")).to_be_visible()
    expect(chief.get_by_role("region", name="Prośby o dołączenie")).to_have_count(0)
    assert status_of(vue_server, workspace_id, email) == "active"
    assert status_of(vue_server, workspace_id, USERS["referee"][0]) is None

    visitor.get_by_role("button", name="Sprawdź ponownie").click()
    expect(visitor.get_by_text("Rywal Zeta").first).to_be_visible()


def test_a_revoked_or_expired_link_stops_working(vue_ui, vue_server):
    vue_ui.allow(r"status of 410")
    name = "Odwołane"
    workspace_id = make_workspace(vue_server, name, "Eta")
    chief = signed_in(vue_ui, "coach")
    members_page(chief, workspace_id, name)
    revoked = create_link(chief)

    email = "spozniona@example.com"
    visitor = vue_ui.page()
    visitor.goto(revoked)
    before = len(vue_server.outbox())
    ask_for_an_account(visitor, email)
    confirmation = re.search(r"https?://\S+/register/[\w-]+", next_mail(visitor, vue_server, before)[1]).group(0)

    chief.get_by_role("button", name=re.compile("Unieważnij link")).click()
    chief.get_by_role("dialog").get_by_role("button", name="Unieważnij").click()
    expect(chief.get_by_role("list", name="Aktywne linki")).to_have_count(0)
    for url, message in ((revoked, "Link z zaproszeniem jest nieprawidłowy"),
                         (confirmation, "Link potwierdzający jest nieprawidłowy")):
        visitor.goto(url)
        expect(visitor.get_by_role("alert")).to_contain_text(message)
        expect(visitor.get_by_role("button", name=re.compile("Wyślij link|Załóż konto|Dołącz"))).to_have_count(0)
    assert vue_server.user_by_email(email) is None

    expired = create_link(chief)
    visitor.goto(expired)
    expect(visitor.get_by_text(name)).to_be_visible()
    with vue_server.db() as db:
        for invite in db.query(WorkspaceInvite).filter(WorkspaceInvite.workspace_id == workspace_id):
            invite.expires_at = utcnow() - timedelta(seconds=1)
        db.commit()
    visitor.reload()
    expect(visitor.get_by_role("alert")).to_contain_text("wygasł")


def test_joining_and_deciding_on_a_phone(vue_ui, vue_server):
    name = "Organizacja o bardzo długiej nazwie, która musi się zawinąć na telefonie"
    workspace_id = make_workspace(vue_server, name, "Theta")
    chief = signed_in(vue_ui, "coach", mobile=True)
    members_page(chief, workspace_id, name)
    link = create_link(chief)
    no_overflow(chief)

    visitor = vue_ui.page(mobile=True)
    visitor.goto(link)
    expect(visitor.get_by_text(name)).to_be_visible()
    no_overflow(visitor)
    visitor.get_by_label("Adres e-mail").fill(USERS["second"][0])
    visitor.get_by_label("Hasło", exact=True).fill(PASSWORD)
    visitor.get_by_role("button", name="Zaloguj się").tap()
    visitor.get_by_role("button", name="Dołącz").tap()
    expect(visitor.get_by_role("status")).to_contain_text("czeka na zatwierdzenie")
    no_overflow(visitor)

    chief.reload()
    requests = chief.get_by_role("region", name="Prośby o dołączenie")
    expect(requests).to_contain_text(USERS["second"][0])
    no_overflow(chief)
    requests.get_by_role("button", name="Zatwierdź").tap()
    expect(chief.get_by_role("status").filter(has_text="Przyjęto")).to_be_visible()
    assert status_of(vue_server, workspace_id, USERS["second"][0]) == "active"
