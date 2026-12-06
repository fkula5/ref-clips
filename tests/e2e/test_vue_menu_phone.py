"""The header on a phone and on a desktop in the Vue interface: the menu button, the keyboard, closing, the way coaches
reach the dictionaries (the menu part of the removed test_mobile.py)."""
import re

from playwright.sync_api import Page, expect

from tests.e2e.conftest import vue_login
from tests.e2e.support import USERS, overflow


def opener(page: Page):
    return page.get_by_role("button", name=re.compile("menu główne"))


def menu(page: Page):
    return page.get_by_role("dialog", name="Menu główne")


def test_the_phone_header_collapses_into_a_menu(vue_ui):
    page = vue_ui.page("admin", mobile=True)
    page.goto("/matches")
    button = opener(page)
    expect(button).to_have_attribute("aria-label", "Otwórz menu główne")
    expect(button).to_have_attribute("aria-expanded", "false")
    expect(page.get_by_role("link", name="Powiadomienia")).to_be_visible()
    expect(page.locator(".q-header").get_by_text("refclips")).to_be_visible()
    expect(page.get_by_role("link", name="Administracja")).to_have_count(0)  # nothing of the menu is shown yet
    assert page.locator(".q-header").bounding_box()["height"] < 70

    button.tap()
    expect(button).to_have_attribute("aria-expanded", "true")
    expect(button).to_have_attribute("aria-label", "Zamknij menu główne")
    for name in ("Mecze", "Klipy", "Grupy szkoleniowe", "Zestawy szkoleniowe", "Administracja"):
        expect(menu(page).get_by_role("link", name=name)).to_be_visible()
    expect(menu(page).get_by_role("button", name="Wyloguj się")).to_be_visible()
    result = overflow(page)
    assert result["scroll"] <= result["client"] and not result["bad"], result
    box = menu(page).bounding_box()
    assert box["x"] >= 0 and box["x"] + box["width"] <= 391, box

    button.tap()
    expect(button).to_have_attribute("aria-expanded", "false")
    expect(menu(page)).to_have_count(0)


def test_a_coach_reaches_the_dictionaries_from_the_phone_menu(vue_ui):
    page = vue_ui.page("coach", mobile=True, viewport={"width": 375, "height": 800})
    page.goto("/matches")
    opener(page).tap()
    menu(page).get_by_role("link", name="Administracja").tap()
    expect(page).to_have_url(re.compile(r"/admin"))
    expect(page.get_by_role("tab", name="Użytkownicy")).to_have_count(0)  # coaches have the dictionaries only
    for path in ("/admin/categories", "/admin/sheet-elements", "/admin/leagues"):
        page.goto(path)
        page.wait_for_load_state("networkidle")
        expect(page.get_by_role("alert")).to_have_count(0)
        result = overflow(page)
        assert result["scroll"] <= result["client"] and not result["bad"], (path, result)


def test_the_phone_menu_works_from_the_keyboard_and_closes_on_escape_and_after_navigation(vue_ui):
    vue_ui.allow("status of 401")  # the requests that find the session ended by the logout
    page = vue_ui.page("admin", mobile=True)
    page.goto("/matches")
    button = opener(page)
    button.focus()
    page.keyboard.press("Enter")
    expect(button).to_have_attribute("aria-expanded", "true")
    expect(menu(page)).to_be_visible()
    page.keyboard.press("Escape")
    expect(button).to_have_attribute("aria-expanded", "false")
    expect(menu(page)).to_have_count(0)
    expect(button).to_be_focused()

    button.press("Space")
    expect(button).to_have_attribute("aria-expanded", "true")
    menu(page).get_by_role("link", name="Klipy").click()
    expect(page).to_have_url(re.compile(r"/clips$"))
    expect(opener(page)).to_have_attribute("aria-expanded", "false")
    expect(menu(page)).to_have_count(0)

    # A session of its own: logging out ends it on the server, and the shared role states must survive.
    own = vue_ui.page(mobile=True)
    vue_login(own, USERS["admin"][0])
    own.wait_for_url("**/matches")
    opener(own).tap()
    menu(own).get_by_role("button", name="Wyloguj się").tap()
    expect(own).to_have_url(re.compile(r"/auth/login"))


def test_the_desktop_header_keeps_the_full_navigation(vue_ui):
    page = vue_ui.page("admin")
    page.goto("/matches")
    expect(opener(page)).to_have_count(0)
    nav = page.get_by_role("navigation", name="Menu główne")
    expect(nav.get_by_role("link", name="Administracja")).to_be_visible()
    expect(nav.get_by_role("link", name="Klipy")).to_be_visible()
    expect(page.get_by_role("button", name="Wyloguj się")).to_be_visible()
    expect(page.get_by_role("link", name="Powiadomienia")).to_be_visible()
    assert page.locator(".q-header").bounding_box()["height"] < 70
