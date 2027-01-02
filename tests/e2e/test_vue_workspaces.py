"""Workspaces in the Vue interface: stories WS-01, WS-02, WS-05, WS-06, WS-07 and WS-08, on a server of their own,
because a second workspace changes the menu of everybody else's tests.
"""
import itertools
import re
import shutil
import tempfile
from pathlib import Path

import pytest
from playwright.sync_api import Page, expect
from sqlalchemy import select

from app.models import DEFAULT_WORKSPACE_ID, AuthSession, Comment, Match, User, Workspace, WorkspaceMember
from tests.e2e.conftest import UI, VUE_DIST, vue_login
from tests.e2e.support import USERS, Server, overflow
from tests.e2e.test_vue_player import PLAY

counter = itertools.count(1)


@pytest.fixture(scope="module")
def vue_server(sample_video):
    workdir = Path(tempfile.mkdtemp(prefix="refclips-e2e-ws-"))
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
    helper.allow(r"status of 401 .*/api/frontend/session")  # every test signs in from a signed-out page
    yield helper
    helper.close()


def signed_in(vue_ui, who: str, *, mobile: bool = False) -> Page:
    page = vue_ui.page(mobile=mobile)
    vue_login(page, USERS[who][0])
    page.wait_for_url("**/matches")
    return page


def make_workspace(vue_server, name: str, *members: str, coordinator: str | None = None,
                   coaches: tuple[str, ...] = ()) -> int:
    with vue_server.db() as db:
        workspace = Workspace(name=name)
        db.add(workspace)
        db.commit()
        for key in members:
            db.get(User, vue_server.users[key]).set_member_roles(
                workspace.id, {"coach"} if key in coaches else {"referee"})
        if coordinator:
            workspace.coordinator_id = vue_server.users[coordinator]
        db.commit()
        return workspace.id


def match_in(vue_server, workspace_id: int, team: str) -> int:
    match_id = vue_server.make_match(team_a=team, team_b=f"Rywal {team}")
    with vue_server.db() as db:
        db.get(Match, match_id).workspace_id = workspace_id
        db.commit()
    return match_id


def member_roles(vue_server, workspace_id: int, who: str):
    with vue_server.db() as db:
        member = db.get(WorkspaceMember, (workspace_id, vue_server.users[who]))
        return None if member is None else member.roles


def switcher(page: Page):
    return page.locator(".workspace-switcher")


def switch_to(page: Page, name: str) -> None:
    switcher(page).click()
    page.get_by_role("option", name=name, exact=True).click()
    expect(switcher(page)).to_contain_text(name)


def choose(page: Page, label: str, option: str) -> None:
    page.get_by_role("combobox", name=label).click()
    page.get_by_role("option", name=option).click()


def row(page: Page, name: str):
    return page.locator(".q-item").filter(has_text=name)


def shows(page: Page, team: str, visible: bool = True) -> None:
    found = page.get_by_text(f"Rywal {team}")
    if visible:
        expect(found.first).to_be_visible()
    else:
        expect(found).to_have_count(0)


def test_from_a_new_workspace_to_working_in_it(vue_ui, vue_server):
    name = "RC 2026/27"
    admin = signed_in(vue_ui, "admin")
    expect(switcher(admin)).to_have_count(0)  # one workspace: nothing to switch

    # WS-01
    admin.goto("/admin/workspaces")
    admin.get_by_label("Nazwa organizacji").fill(name)
    admin.get_by_role("button", name="Utwórz").click()
    expect(admin).to_have_url(re.compile(r"/workspaces/\d+$"))
    workspace_id = int(admin.url.rsplit("/", 1)[-1])
    expect(admin.get_by_role("heading", name=name)).to_be_visible()
    expect(admin.get_by_text("Brak koordynatora")).to_be_visible()
    expect(switcher(admin)).to_be_visible()

    # WS-02
    choose(admin, "Konto koordynatora", "Cezary Trener (trener@example.com)")
    admin.get_by_role("button", name="Zapisz koordynatora").click()
    expect(admin.get_by_text("Koordynator: Cezary Trener").first).to_be_visible()
    for key in ("coach2", "referee"):
        choose(admin, "Konto do dodania", f"{USERS[key][1]} ({USERS[key][0]})")
        admin.get_by_role("button", name="Dodaj do organizacji").click()
        expect(row(admin, USERS[key][1])).to_contain_text("Sędzia")
    assert member_roles(vue_server, workspace_id, "referee") == {"referee"}

    match_in(vue_server, DEFAULT_WORKSPACE_ID, "Alfa")
    there = match_in(vue_server, workspace_id, "Beta")

    # WS-06, WS-07: the coordinator switches, and only one workspace is ever on screen
    chief = signed_in(vue_ui, "coach")
    expect(switcher(chief)).to_contain_text("PZK")
    shows(chief, "Alfa")
    shows(chief, "Beta", False)
    second_tab = chief.context.new_page()
    second_tab.goto("/matches")
    shows(second_tab, "Alfa")
    switch_to(chief, name)
    shows(chief, "Beta")
    shows(chief, "Alfa", False)
    shows(second_tab, "Beta")  # the other tab follows
    shows(second_tab, "Alfa", False)
    second_tab.close()
    chief.reload()
    expect(switcher(chief)).to_contain_text(name)

    # WS-05
    chief.get_by_role("navigation", name="Menu główne").get_by_role("link", name="Organizacja").click()
    expect(chief.get_by_role("heading", name=name)).to_be_visible()
    expect(chief.get_by_role("button", name="Zapisz koordynatora")).to_have_count(0)
    expect(chief.get_by_text("@example.com")).to_have_count(0)
    expect(chief.get_by_text(USERS["outsider"][1])).to_have_count(0)
    daria = row(chief, "Daria Trenerka")
    daria.get_by_role("button", name="Mianuj szkoleniowcem").click()
    expect(daria).to_contain_text("Szkoleniowiec")
    daria.get_by_role("button", name="Odbierz rolę szkoleniowca").click()
    chief.get_by_role("dialog").get_by_role("button", name="Odbierz").click()
    expect(daria.get_by_role("button", name="Mianuj szkoleniowcem")).to_be_visible()
    daria.get_by_role("button", name="Mianuj szkoleniowcem").click()
    expect(daria).to_contain_text("Szkoleniowiec")
    assert member_roles(vue_server, workspace_id, "coach2") == {"coach", "referee"}

    coach = signed_in(vue_ui, "coach2")
    switch_to(coach, name)
    coach.get_by_role("navigation", name="Menu główne").get_by_role("link", name="Organizacja").click()
    expect(row(coach, "Roman Sędzia")).to_be_visible()
    for label in ("Mianuj szkoleniowcem", "Odbierz rolę szkoleniowca"):
        expect(coach.get_by_role("button", name=label)).to_have_count(0)
    expect(row(coach, "Cezary Trener").get_by_role("button")).to_have_count(0)
    roman = row(coach, "Roman Sędzia")
    roman.get_by_role("button", name="Odbierz rolę sędziego").click()
    expect(roman.get_by_role("button", name="Nadaj rolę sędziego")).to_be_visible()
    roman.get_by_role("button", name="Usuń z organizacji").click()
    expect(coach.get_by_role("dialog")).to_contain_text("Publiczne linki tej osoby")
    coach.get_by_role("dialog").get_by_role("button", name="Usuń", exact=True).click()
    removal = coach.get_by_role("status").filter(has_text="Usunięto z organizacji: Roman Sędzia.")
    expect(removal).to_be_in_viewport()
    expect(removal).to_be_focused()  # the closing dialog does not take the focus back
    expect(row(coach, "Roman Sędzia").get_by_role("button")).to_have_count(0)
    assert member_roles(vue_server, workspace_id, "referee") is None

    # the removed member: one workspace, so no switcher, and the other one's content is not there
    vue_ui.allow("status of 404")
    removed = signed_in(vue_ui, "referee")
    expect(switcher(removed)).to_have_count(0)
    removed.goto(f"/matches/{there}")
    expect(removed.get_by_role("alert")).to_contain_text("Nie ma takiego meczu")


def test_an_empty_organisation_does_not_blame_the_filters(vue_ui, vue_server):
    name = f"Pusta {next(counter)}"
    make_workspace(vue_server, name, "coach", coaches=("coach",))
    page = signed_in(vue_ui, "coach")
    switch_to(page, name)
    expect(page.get_by_role("heading", name="Nie ma jeszcze meczów")).to_be_visible()
    expect(page.get_by_text("Zmień filtry")).to_have_count(0)
    page.goto("/matches?mine=1")
    expect(page.get_by_role("heading", name="Brak meczów dla wybranych filtrów")).to_be_visible()
    page.goto("/clips")
    expect(page.get_by_text("Nie ma jeszcze klipów.")).to_be_visible()
    page.goto("/clips?since=2030-01-01")
    expect(page.get_by_text("Brak klipów dla wybranych filtrów.")).to_be_visible()


def test_a_direct_link_opens_the_object_and_selects_its_workspace(vue_ui, vue_server):
    name = f"Link {next(counter)}"
    workspace_id = make_workspace(vue_server, name, "coach")
    match_id = match_in(vue_server, workspace_id, "Gamma")
    page = signed_in(vue_ui, "coach")
    switch_to(page, "PZK")
    page.goto(f"/matches/{match_id}")
    expect(page.get_by_role("heading", name=re.compile("Gamma"))).to_be_visible()
    expect(switcher(page)).to_contain_text(name)
    page.get_by_role("navigation", name="Menu główne").get_by_role("link", name="Mecze").click()
    shows(page, "Gamma")
    shows(page, "Alfa", False)

    # switching away from an object page leads to the list of the chosen workspace
    page.goto(f"/matches/{match_id}")
    switch_to(page, "PZK")
    expect(page).to_have_url(re.compile(r"/matches$"))
    shows(page, "Gamma", False)


def test_an_unsaved_form_can_refuse_the_switch(vue_ui, vue_server):
    name = f"Formularz {next(counter)}"
    workspace_id = make_workspace(vue_server, name, "coach", coaches=("coach",))
    match_id = match_in(vue_server, DEFAULT_WORKSPACE_ID, "Delta")
    page = signed_in(vue_ui, "coach")
    switch_to(page, "PZK")
    with vue_server.db() as db:
        db.get(Match, match_id).created_by = vue_server.users["coach"]
        db.commit()
    page.goto(f"/matches/{match_id}/edit")
    team = page.get_by_label("Nazwa drużyny").first
    expect(team).to_have_value("Delta")
    team.fill("Zmieniona")
    switcher(page).click()
    page.get_by_role("option", name=name, exact=True).click()
    page.get_by_role("dialog").get_by_role("button", name="Zostań").click()
    expect(page).to_have_url(re.compile(r"/edit$"))
    expect(switcher(page)).to_contain_text("PZK")
    with vue_server.db() as db:
        sessions = db.query(AuthSession.workspace_id).filter(AuthSession.user_id == vue_server.users["coach"])
        assert sessions.order_by(AuthSession.id.desc()).first()[0] != workspace_id


def test_an_account_without_a_workspace_sees_only_a_notice(vue_ui, vue_server):
    with vue_server.db() as db:
        db.query(WorkspaceMember).filter(WorkspaceMember.user_id == vue_server.users["second"]).delete()
        db.commit()
    page = vue_ui.page()
    vue_login(page, USERS["second"][0])
    expect(page.get_by_role("heading", name="Brak organizacji")).to_be_visible()
    expect(page.get_by_role("link", name="Klipy")).to_have_count(0)
    expect(page.get_by_role("link", name="Powiadomienia")).to_have_count(0)
    expect(page.get_by_role("button", name="Wyloguj się")).to_be_visible()
    page.goto("/clips")
    expect(page.get_by_role("heading", name="Brak organizacji")).to_be_visible()


def test_switching_and_managing_members_on_a_phone(vue_ui, vue_server):
    name = f"Organizacja o bardzo długiej nazwie, która musi się zawinąć {next(counter)}"
    workspace_id = make_workspace(vue_server, name, "coach", "coach2", coordinator="coach")
    match_in(vue_server, workspace_id, "Epsilon")
    page = signed_in(vue_ui, "coach", mobile=True)
    page.get_by_role("button", name=re.compile("menu główne")).tap()
    menu = page.get_by_role("dialog", name="Menu główne")
    menu.get_by_text("PZK", exact=True).tap()
    expect(page.locator(".current-workspace")).to_contain_text("PZK")
    page.get_by_role("button", name=re.compile("menu główne")).tap()
    menu.get_by_text(name, exact=True).tap()
    expect(page.locator(".current-workspace")).to_contain_text(name)
    shows(page, "Epsilon")
    shows(page, "Alfa", False)

    page.get_by_role("button", name=re.compile("menu główne")).tap()
    menu.get_by_role("link", name="Organizacja").tap()
    daria = row(page, "Daria Trenerka")
    expect(daria.get_by_role("button", name="Usuń z organizacji")).to_be_visible()
    result = overflow(page)
    assert result["scroll"] <= result["client"] and not result["bad"], result
    daria.get_by_role("button", name="Mianuj szkoleniowcem").tap()
    expect(daria).to_contain_text("Szkoleniowiec")

    admin = signed_in(vue_ui, "admin", mobile=True)
    for path in ("/admin/workspaces", f"/workspaces/{workspace_id}"):
        admin.goto(path)
        expect(admin.get_by_role("heading", name=re.compile("Organizacj")).first).to_be_visible()
        admin.wait_for_load_state("networkidle")
        result = overflow(admin)
        assert result["scroll"] <= result["client"] and not result["bad"], (path, result)


def test_archiving_and_restoring_a_workspace(vue_ui, vue_server):
    name = f"Sezon {next(counter)}"
    workspace_id = make_workspace(vue_server, name, "coach", "referee", coordinator="coach")
    match_id = match_in(vue_server, workspace_id, "Zeta")
    video_id = vue_server.make_ready_video(match_id)
    archived_name = f"{name} (zarchiwizowana)"
    vue_ui.allow(r"status of 410 .*/join/")  # the dead invite link

    coordinator = signed_in(vue_ui, "coach")
    coordinator.goto(f"/workspaces/{workspace_id}")
    expect(coordinator.get_by_role("button", name="Zarchiwizuj organizację")).to_have_count(0)
    coordinator.get_by_role("button", name="Utwórz link").click()
    invite = coordinator.get_by_label("Link z zaproszeniem", exact=True).input_value()

    referee = signed_in(vue_ui, "referee")
    switch_to(referee, name)
    referee.goto(f"/matches/{match_id}")
    expect(referee.get_by_label("Dodaj komentarz")).to_be_visible()

    # WS-08: confirmed, by the global administrator
    admin = signed_in(vue_ui, "admin")
    admin.goto(f"/workspaces/{workspace_id}")
    admin.get_by_role("button", name="Zarchiwizuj organizację").click()
    dialog = admin.get_by_role("dialog")
    expect(dialog).to_contain_text("publiczne linki będą działać")
    dialog.get_by_role("button", name="Zarchiwizuj", exact=True).click()
    expect(admin.get_by_text(f"Zarchiwizowano organizację „{name}”.")).to_be_visible()
    expect(admin.get_by_role("button", name="Przywróć organizację")).to_be_visible()
    expect(admin.get_by_role("button", name="Utwórz link")).to_have_count(0)
    expect(admin.get_by_role("button", name="Zarchiwizuj organizację")).to_have_count(0)
    admin.goto("/admin/workspaces")
    expect(row(admin, name)).to_contain_text("zarchiwizowana")

    referee.reload()
    # Nobody keeps an archived workspace selected, and a link to its match still opens it.
    expect(referee.get_by_role("status").filter(has_text="jest zarchiwizowana")).to_be_visible()
    expect(switcher(referee)).to_contain_text(archived_name)
    expect(referee.get_by_role("heading", name=re.compile("Zeta"))).to_be_visible()
    expect(referee.get_by_label("Dodaj komentarz")).to_have_count(0)
    expect(referee.get_by_role("button", name="Udostępnij nagranie")).to_have_count(0)
    expect(referee.get_by_role("link", name=re.compile("Pobierz nagranie")).first).to_be_visible()

    referee.goto(f"/recordings/{video_id}")
    player = referee.locator("video")
    expect(player).to_be_visible()
    player.evaluate(PLAY)
    referee.wait_for_function("() => document.querySelector('video').currentTime > 0.2")
    player.evaluate("video => video.pause()")
    expect(referee.get_by_role("link", name="Pobierz nagranie")).to_be_visible()
    for action in ("Wytnij", "Znacznik z notatką", "Początek"):
        expect(referee.get_by_role("button", name=re.compile(action))).to_have_count(0)

    referee.goto("/matches")
    switch_to(referee, "PZK")
    switcher(referee).click()
    expect(referee.get_by_role("option", name=archived_name, exact=True)).to_be_visible()
    referee.keyboard.press("Escape")

    visitor = vue_ui.page()
    visitor.goto(invite)
    expect(visitor.get_by_text("nie przyjmuje nowych osób")).to_be_visible()

    phone = signed_in(vue_ui, "referee", mobile=True)
    phone.goto(f"/matches/{match_id}")
    expect(phone.get_by_role("status").filter(has_text="jest zarchiwizowana")).to_be_visible()
    result = overflow(phone)
    assert result["scroll"] <= result["client"] and not result["bad"], result
    phone.get_by_role("button", name=re.compile("menu główne")).tap()
    expect(phone.get_by_role("dialog", name="Menu główne").get_by_text(archived_name)).to_be_visible()

    admin.goto(f"/workspaces/{workspace_id}")
    admin.get_by_role("button", name="Przywróć organizację").click()
    admin.get_by_role("dialog").get_by_role("button", name="Przywróć", exact=True).click()
    expect(admin.get_by_text(f"Przywrócono organizację „{name}”.")).to_be_visible()
    expect(admin.get_by_role("button", name="Utwórz link")).to_be_visible()

    referee.goto(f"/matches/{match_id}")
    expect(referee.get_by_label("Dodaj komentarz")).to_be_visible()
    expect(referee.get_by_role("status").filter(has_text="jest zarchiwizowana")).to_have_count(0)


def test_the_self_assessment_sheet_is_a_switch_per_workspace(vue_ui, vue_server):
    name = f"Bez arkusza {next(counter)}"
    workspace_id = make_workspace(vue_server, name, "referee")
    match_id = match_in(vue_server, workspace_id, "Arkusz")
    referee = signed_in(vue_ui, "referee")
    switch_to(referee, name)
    menu = referee.get_by_role("navigation", name="Menu główne")
    referee.goto(f"/matches/{match_id}")
    expect(referee.get_by_role("heading", name="Protokół meczu")).to_be_visible()
    expect(referee.get_by_role("button", name="Wypełnij samoocenę")).to_have_count(0)
    expect(menu.get_by_role("link", name="Samooceny")).to_have_count(0)

    admin = signed_in(vue_ui, "admin")
    admin.goto("/admin/workspaces")
    toggle = admin.get_by_role("switch", name=f"Arkusz samooceny: {name}")
    expect(toggle).not_to_be_checked()
    toggle.click()
    expect(admin.get_by_role("status").filter(has_text=f"w organizacji „{name}” jest włączony")).to_be_visible()
    expect(toggle).to_be_checked()

    referee.reload()
    expect(menu.get_by_role("link", name="Samooceny")).to_be_visible()
    referee.get_by_role("button", name="Wypełnij samoocenę").click()
    expect(referee).to_have_url(re.compile(r"/self-assessments/\d+/edit$"))
    draft = referee.url

    toggle.click()
    expect(admin.get_by_role("status").filter(has_text=f"w organizacji „{name}” jest wyłączony")).to_be_visible()

    referee.goto(draft)  # the editor gives way to the read-only view
    expect(referee).to_have_url(re.compile(r"/self-assessments/\d+$"))
    expect(referee.get_by_text("tę samoocenę można tylko przeglądać i pobierać")).to_be_visible()
    expect(referee.get_by_role("link", name="Pobierz PDF")).to_be_visible()
    for label in ("Usuń szkic", "Zapisz szkic", "Wyślij samoocenę"):
        expect(referee.get_by_role("button", name=label)).to_have_count(0)
    expect(referee.get_by_role("link", name="Edytuj szkic")).to_have_count(0)
    menu.get_by_role("link", name="Samooceny").click()  # still there: the draft can be read
    expect(referee.get_by_role("list", name="Moje samooceny").locator(".q-item")).to_have_count(1)
    expect(referee.get_by_role("link", name="Nowa samoocena: mecz spoza systemu")).to_have_count(0)


def test_a_tab_left_on_another_organisation_cannot_write_there(vue_ui, vue_server):
    name = f"Karty {next(counter)}"
    make_workspace(vue_server, name, "coach", coaches=("coach",))
    match_id = match_in(vue_server, DEFAULT_WORKSPACE_ID, "Karty")

    def written():
        with vue_server.db() as db:
            return [(c.body, c.workspace_id) for c in db.scalars(select(Comment).where(Comment.match_id == match_id))]

    page = signed_in(vue_ui, "coach")
    page.goto(f"/matches/{match_id}")
    box = page.get_by_label("Dodaj komentarz")
    box.fill("Niezapisany tekst")
    other_tab = page.context.new_page()
    other_tab.goto("/matches")
    switch_to(other_tab, name)
    expect(page.get_by_text("Ta strona dotyczy poprzedniej.")).to_be_visible()

    vue_ui.allow("status of 409")
    page.get_by_role("button", name="Zapisz komentarz").click()
    expect(page.get_by_role("alert").filter(has_text="Ta karta nie pokazuje")).to_be_visible()
    expect(box).to_have_value("Niezapisany tekst")
    assert written() == []

    switch_to(other_tab, "PZK")
    expect(page.get_by_text("Ta strona dotyczy poprzedniej.")).to_have_count(0)
    page.get_by_role("button", name="Zapisz komentarz").click()
    expect(box).to_have_value("")
    assert written() == [("Niezapisany tekst", DEFAULT_WORKSPACE_ID)]
