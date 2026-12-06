"""The Vue host no longer sends anyone to the classic interface: no menu link, no admin button, and classic-only
addresses end up on the matching Vue page.
"""
import re

from playwright.sync_api import expect


def test_sidebar_and_admin_have_no_way_to_the_classic_interface(vue_ui):
    page = vue_ui.page("admin", viewport={"width": 1280, "height": 800})
    page.goto("/admin/users")
    expect(page.get_by_role("heading", level=1)).to_be_visible()
    expect(page.get_by_role("navigation", name="Menu główne")).to_be_visible()
    assert page.locator("a[href*='view=classic']").count() == 0
    expect(page.get_by_text("Klasyczny widok")).to_have_count(0)


def test_mobile_menu_has_no_classic_link(vue_ui):
    page = vue_ui.page("admin", mobile=True, viewport={"width": 390, "height": 844})
    page.goto("/matches")
    page.get_by_role("button", name="Otwórz menu główne").click()
    expect(page.get_by_role("dialog", name="Menu główne").get_by_role("link", name="Grupy szkoleniowe")).to_be_visible()
    assert page.locator("a[href*='view=classic']").count() == 0
    expect(page.get_by_text("Klasyczny widok")).to_have_count(0)


def test_classic_only_addresses_land_on_the_vue_page(vue_ui, vue_server):
    match_id = vue_server.make_match(level="II liga")
    page = vue_ui.page("admin", viewport={"width": 1280, "height": 800})

    page.goto("/groups/new")
    expect(page).to_have_url(re.compile(r"/groups$"))
    expect(page.get_by_role("heading", level=1, name="Grupy szkoleniowe")).to_be_visible()

    page.goto("/sets/new")
    expect(page).to_have_url(re.compile(r"/training-sets$"))
    expect(page.get_by_role("heading", level=1, name="Zestawy szkoleniowe")).to_be_visible()

    page.goto(f"/matches/{match_id}/delete")
    expect(page).to_have_url(re.compile(rf"/matches/{match_id}$"))
    expect(page.get_by_role("heading", level=1)).to_be_visible()
    expect(page.locator("form[action$='/delete']")).to_have_count(0)


def test_server_error_page_has_no_classic_menu_and_leads_back_to_the_app(vue_ui):
    vue_ui.allow(r"status of 404")  # the document itself
    page = vue_ui.page("admin", viewport={"width": 1280, "height": 800})
    response = page.goto("/clips/999999/file")
    assert response is not None and response.status == 404
    expect(page.get_by_role("heading", level=1, name="Nie znaleziono")).to_be_visible()
    assert page.locator("nav, a[href*='classic'], a[href='/']").count() == 0
    page.get_by_role("link", name="Wróć do aplikacji").click()
    expect(page).to_have_url(re.compile(r"/matches$"))
    expect(page.get_by_role("heading", level=1, name="Mecze")).to_be_visible()
