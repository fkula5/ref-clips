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
