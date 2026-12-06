"""The clip tab of the match page on the Vue host: the person, category, quarter and described filters with the
address and the Back button, the empty answer, and the tab on a phone (the removed test_clips_tab.py).
"""
import re

import pytest
from playwright.sync_api import Page, expect

from tests.e2e.support import overflow
from tests.e2e.test_vue_clip_page import six_clips

ROWS = "#klipy .q-item"


def times(page: Page) -> list[str]:
    return page.locator(f"{ROWS} .info-time").all_inner_texts()


def choose(page: Page, label: str, option: str | re.Pattern) -> None:
    page.get_by_label(label, exact=True).click()
    page.get_by_role("option", name=option, exact=True if isinstance(option, str) else False).click()


def clear(page: Page, label: str) -> None:
    field = page.locator("label.q-field").filter(has=page.locator(f"input[aria-label='{label}']"))
    field.get_by_role("button", name="Wyczyść").click()


def open_tab(vue_ui, *, mobile=False) -> tuple[Page, int, dict[str, int]]:
    match_id, _, ids = six_clips(vue_ui)
    page = vue_ui.page("admin", mobile=mobile)
    page.goto(f"/matches/{match_id}")
    return page, match_id, ids


def test_the_filters_narrow_the_list_and_the_address_without_a_reload(vue_ui):
    page, match_id, _ = open_tab(vue_ui)
    expect(page.get_by_role("heading", name="Klipy (6, nieopisane: 2)")).to_be_visible()
    expect(page.locator(ROWS)).to_have_count(6)
    first = page.locator(ROWS).first
    expect(first).to_contain_text("0:10")
    expect(first).to_contain_text("kroki")
    expect(first).to_contain_text("Przekroczenie linii")
    page.evaluate("window.__bez_przeladowania = true")

    choose(page, "Sędzia", "CC · Roman Sędzia")
    expect(page).to_have_url(re.compile(r"person=u\d+"))
    expect(page.locator(ROWS)).to_have_count(2)
    assert times(page) == ["0:10", "0:40"]
    assert "category_id" not in page.url and "period" not in page.url, page.url

    choose(page, "Kategoria", "kroki")
    expect(page).to_have_url(re.compile(r"category_id=\d+"))
    expect(page.locator(ROWS)).to_have_count(2)
    choose(page, "Kwarta", "Q2")
    expect(page).to_have_url(re.compile(r"period=Q2"))
    expect(page.locator(ROWS)).to_have_count(1)
    assert times(page) == ["0:40"]
    expect(page.get_by_text("Pokazano 1 z 6.")).to_be_visible()

    clear(page, "Sędzia")
    clear(page, "Kategoria")
    expect(page.locator(ROWS)).to_have_count(3)
    choose(page, "Opis klipu", "Nieopisane")
    expect(page).to_have_url(re.compile(r"described=0"))
    expect(page.locator(ROWS)).to_have_count(1)
    assert times(page) == ["0:48"]
    clear(page, "Kwarta")
    choose(page, "Sędzia", "Cały zespół")
    expect(page.get_by_text("Brak klipów dla wybranych filtrów.")).to_be_visible()
    clear(page, "Opis klipu")
    expect(page.locator(ROWS)).to_have_count(1)
    expect(page.locator(ROWS).first).to_contain_text("Kontakt z ławką")
    assert page.evaluate("window.__bez_przeladowania === true"), "filtering reloaded the page"
    expect(page.get_by_role("heading", name="Klipy (6, nieopisane: 2)")).to_be_visible()  # the heading counts the whole match

    page.reload()
    expect(page.locator(ROWS)).to_have_count(1)
    expect(page.get_by_label("Sędzia", exact=True)).to_have_value("Cały zespół")
    clear(page, "Sędzia")
    expect(page.locator(ROWS)).to_have_count(6)
    expect(page).to_have_url(re.compile(rf"/matches/{match_id}\??$"))


@pytest.mark.xfail(strict=True, reason="MatchDetailView changes the filters with router.replace, so Back leaves the "
                                       "page instead of restoring the previous filter")
def test_back_restores_the_previous_filter(vue_ui):
    page, match_id, _ = open_tab(vue_ui)
    choose(page, "Kwarta", "Q2")
    expect(page.locator(ROWS)).to_have_count(3)
    choose(page, "Opis klipu", "Nieopisane")
    expect(page.locator(ROWS)).to_have_count(1)
    page.go_back()
    expect(page).to_have_url(re.compile(r"\?period=Q2$"))
    expect(page.locator(ROWS)).to_have_count(3)


def test_the_filters_in_the_address_are_applied_on_arrival(vue_ui):
    match_id, _, _ = six_clips(vue_ui)
    page = vue_ui.page("admin")
    page.goto(f"/matches/{match_id}?described=1&period=Q2")
    expect(page.locator(ROWS)).to_have_count(2)
    assert times(page) == ["0:40", "0:45"]
    expect(page.get_by_label("Opis klipu", exact=True)).to_have_value("Opisane")
    expect(page.get_by_label("Kwarta", exact=True)).to_have_value("Q2")


def test_the_clip_tab_on_a_phone_lists_cards_with_working_filters(vue_ui):
    vue_ui.allow("Failed to load resource")  # the placeholder clip files are not playable
    page, match_id, _ = open_tab(vue_ui, mobile=True)
    expect(page.locator(ROWS)).to_have_count(6)
    result = overflow(page)
    assert result["scroll"] <= result["client"] and not result["bad"], result
    for card in page.locator(ROWS).all():
        box = card.bounding_box()
        assert box["x"] >= 0 and box["x"] + box["width"] <= 391, box

    page.get_by_role("button", name="Pokaż filtry").click()
    choose(page, "Kwarta", "Q2")
    expect(page.locator(ROWS)).to_have_count(3)
    result = overflow(page)
    assert result["scroll"] <= result["client"] and not result["bad"], result
    page.locator(ROWS).first.get_by_role("link").tap()
    expect(page).to_have_url(re.compile(r"/clips/\d+"))
    result = overflow(page)
    assert result["scroll"] <= result["client"] and not result["bad"], result
