"""Editing the roles of an account in the Vue admin panel, on a desktop and on a phone (the roles part of the removed
test_admin_panel.py)."""
import itertools

import pytest
from playwright.sync_api import expect

from app import accounts
from app.models import DEFAULT_WORKSPACE_ID, User
from tests.e2e.support import overflow

counter = itertools.count(1)


def make_user(vue_server, name: str, email: str) -> int:
    with vue_server.db() as db:
        user = accounts.create_user(db, email=email, name=name, roles=["referee"], password=None,
                                    workspace_id=DEFAULT_WORKSPACE_ID)
        db.commit()
        return user.id


def roles_of(vue_server, user_id: int) -> set[str]:
    with vue_server.db() as db:
        return db.get(User, user_id).roles_in(DEFAULT_WORKSPACE_ID)


@pytest.mark.parametrize("mobile", [False, True], ids=["desktop", "phone"])
def test_an_admin_edits_the_roles_of_an_account_with_a_long_name_and_address(vue_ui, vue_server, mobile):
    n = next(counter)
    name = f"Aleksandra Wiśniewska-Kowalczyk {n}"
    user_id = make_user(vue_server, name, f"ktos.z.bardzo.dlugim.adresem.pocztowym{n}@subdomena-firmowa.example.com")
    page = vue_ui.page("admin", mobile=mobile)
    page.goto("/admin/users")
    card = page.locator(".q-item").filter(has_text=name)
    expect(card).to_have_count(1)
    expect(card).to_contain_text("Aktywne")
    result = overflow(page)
    assert result["scroll"] <= result["client"] and not result["bad"], result
    if mobile:
        box = card.bounding_box()
        assert box["x"] >= 0 and box["x"] + box["width"] <= 391, box

    card.get_by_role("button", name="Edytuj role").click()
    roles = card.get_by_label("Role użytkownika")
    roles.click()
    options = page.get_by_role("option")
    assert {"szkoleniowiec"} <= {text.strip() for text in options.all_inner_texts()}
    page.get_by_role("option", name="szkoleniowiec", exact=True).click()
    page.keyboard.press("Escape")
    result = overflow(page)
    assert result["scroll"] <= result["client"] and not result["bad"], result
    card.get_by_role("button", name="Anuluj").click()  # backing out changes nothing
    assert roles_of(vue_server, user_id) == {"referee"}

    card.get_by_role("button", name="Edytuj role").click()
    card.get_by_label("Role użytkownika").click()
    page.get_by_role("option", name="szkoleniowiec", exact=True).click()
    page.keyboard.press("Escape")
    with page.expect_response(lambda r: r.url.endswith(f"/admin/users/{user_id}/roles") and r.request.method == "POST"):
        card.get_by_role("button", name="Zapisz role").click()
    expect(page.get_by_role("status").filter(has_text=f"Zapisano role: {name}.")).to_be_visible()
    assert roles_of(vue_server, user_id) == {"referee", "coach"}
    expect(page.locator(".q-item").filter(has_text=name)).to_contain_text("szkoleniowiec")
    result = overflow(page)
    assert result["scroll"] <= result["client"] and not result["bad"], result
