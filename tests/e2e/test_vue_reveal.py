"""Messages and forms brought up by an action are on screen and focused, wherever on the page the action was."""
import re

from playwright.sync_api import Locator, Page, expect

PHONE_HEIGHT = 844


def shown(target: Locator) -> None:
    expect(target).to_be_in_viewport()
    expect(target).to_be_focused()


def scrolled_to(page: Page, button: Locator) -> None:
    button.scroll_into_view_if_needed()
    assert page.evaluate("window.scrollY") > 0, "the page is too short to prove anything"


def test_a_match_form_error_comes_into_view(vue_ui):
    vue_ui.allow(r"status of 422")
    page = vue_ui.page("referee", mobile=True)
    page.goto("/matches/new")
    page.get_by_label("Data meczu").fill("2026-11-07")
    save = page.get_by_role("button", name="Zapisz mecz")
    scrolled_to(page, save)
    save.click()
    shown(page.get_by_role("alert").filter(has_text=re.compile("U1")))


def test_self_assessment_messages_come_into_view_and_row_actions_stay_put(vue_ui):
    vue_ui.allow(r"status of 422")
    page = vue_ui.page("referee", mobile=True)
    page.goto("/self-assessments/new")
    page.get_by_role("button", name="Załóż samoocenę").click()
    expect(page).to_have_url(re.compile(r"/edit$"))
    add = page.get_by_role("button", name="Dodaj wiersz ręcznie")
    saved = page.get_by_role("status").filter(has_text="Zapisano szkic")
    for count in (1, 2, 3):
        add.click()
        expect(page.get_by_label("Nazwa klipu")).to_have_count(count)
    expect(saved).to_be_attached()
    expect(saved).not_to_be_focused()
    assert page.evaluate("window.scrollY") > 0, "adding a row took the page away from it"

    save = page.get_by_role("button", name="Zapisz szkic")
    scrolled_to(page, save)
    save.click()
    shown(page.get_by_role("status").filter(has_text="Zapisano szkic"))

    send = page.get_by_role("button", name="Wyślij samoocenę")
    scrolled_to(page, send)
    send.click()
    page.get_by_role("dialog").get_by_role("button", name="Wyślij samoocenę").click()
    shown(page.get_by_role("alert"))


def test_a_password_link_comes_into_view_with_the_name_of_the_account(vue_ui, vue_server):
    page = vue_ui.page("admin", mobile=True)
    page.goto("/admin/users")
    name = vue_server.user_name("second")
    button = page.locator(".q-item").filter(has_text=name).get_by_role("button", name="Utwórz link resetu")
    scrolled_to(page, button)
    button.click()
    link = page.get_by_label(f"Skopiuj link do ustawienia hasła: {name}")
    expect(link).to_have_value(re.compile(r"/set-password/"))
    expect(link).to_be_in_viewport()
    assert page.evaluate("document.activeElement.contains(document.querySelector('input[readonly]'))")


def test_the_category_edit_form_comes_into_view(vue_ui):
    page = vue_ui.page("admin")
    page.goto("/admin/categories")
    edit = page.get_by_role("button", name="Edytuj", exact=True)
    expect(edit.first).to_be_visible()
    scrolled_to(page, edit.last)
    edit.last.click()
    form = page.locator(".q-card").filter(has=page.get_by_label("Nazwa", exact=True))
    shown(form)

    scrolled_to(page, edit.last)
    edit.last.click()  # the same entry again, with the form already open
    shown(form)
