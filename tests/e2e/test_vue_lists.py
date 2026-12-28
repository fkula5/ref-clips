"""The match list and the clip library on the Vue host: filters (league, person, dates), clearing, pagination with Back and
the phone cards (the removed test_lists.py).
"""
import re
from datetime import date, timedelta
from types import SimpleNamespace

import pytest
from playwright.sync_api import Page, expect

from tests.e2e.support import overflow

PAGINATION_LEVEL = "Liga Paginacyjna"
FILTER_LEVEL = "Liga Filtrowa"
LIBRARY_LEVEL = "Liga Biblioteczna"
ROWS = ".match-list .match-row"
LIBRARY_ROWS = ".clip-result"


@pytest.fixture(scope="module")
def world(vue_server):
    """27 matches of one league (two pages of 25), three of another with other dates and a crew with an account,
    and two matches with clips on different dates for the library."""
    start = date(2025, 3, 1)
    for i in range(27):
        vue_server.make_match(level=PAGINATION_LEVEL, day=start + timedelta(days=i), team_a=f"Gospodarz {i:02d}",
                              team_b="Goście")
    for i in range(3):
        vue_server.make_match(level=FILTER_LEVEL, day=date(2025, 1, 10) + timedelta(days=i), team_a=f"Filtr {i}",
                              team_b="Goście", officials=(("CC", "second"), ("U1", "Jan Obcy")))
    early = vue_server.make_match(level=LIBRARY_LEVEL, day=date(2030, 5, 10), team_a="Biblioteka", team_b="Wcześniej",
                                  officials=(("CC", "referee"), ("U1", "Kasia Żółć")))
    late = vue_server.make_match(level=LIBRARY_LEVEL, day=date(2030, 9, 10), team_a="Biblioteka", team_b="Później",
                                 officials=(("CC", "referee"), ("U1", "Kasia Żółć")))
    clips = {}
    for key, match_id, official, category in (("early", early, "CC", "kroki"), ("late", late, "U1", "aut")):
        video_id = vue_server.make_ready_video(match_id)
        vue_server.set_mark(video_id, "Q1", 5.0)
        clips[key] = vue_server.insert_clip(video_id, 20.0, official=official, category=category, described=True,
                                            file=True, description=f"Klip biblioteki {key}")
    return SimpleNamespace(early=early, late=late, clips=clips)


def choose(page: Page, label: str, option: str | re.Pattern) -> None:
    page.get_by_label(label, exact=True).click()
    page.get_by_role("option", name=option, exact=isinstance(option, str)).click()


def apply_filters(page: Page) -> None:
    page.get_by_role("button", name="Filtruj").click()


def test_the_match_filters_swap_the_list_and_the_address_without_a_reload(vue_ui, world):
    page = vue_ui.page("admin")
    page.goto("/matches")
    expect(page.locator(ROWS).first).to_be_visible()
    page.evaluate("window.__bez_przeladowania = true")

    choose(page, "Liga", FILTER_LEVEL)
    apply_filters(page)
    expect(page).to_have_url(re.compile(r"level=Liga(\+|%20)Filtrowa"))
    expect(page.locator(ROWS)).to_have_count(3)
    expect(page.get_by_text("Liczba meczów: 3")).to_be_visible()

    choose(page, "Sędzia", "Ula Druga")
    apply_filters(page)
    expect(page).to_have_url(re.compile(r"person=u\d+"))
    expect(page.locator(ROWS)).to_have_count(3)
    page.get_by_label("Data od").fill("2025-01-11")
    apply_filters(page)
    expect(page).to_have_url(re.compile(r"date_from=2025-01-11"))
    expect(page.locator(ROWS)).to_have_count(2)
    page.get_by_label("Data do").fill("2025-01-11")
    apply_filters(page)
    expect(page.locator(ROWS)).to_have_count(1)
    expect(page.locator(ROWS).first).to_contain_text("11 stycznia 2025")

    page.get_by_label("Data od").fill("2025-01-12")
    apply_filters(page)
    expect(page.get_by_role("heading", name="Brak meczów dla wybranych filtrów")).to_be_visible()
    assert page.evaluate("window.__bez_przeladowania === true"), "filtering reloaded the page"

    page.get_by_role("link", name="Wyczyść").click()
    expect(page).to_have_url(vue_ui.server.base_url + "/matches")
    expect(page.locator(ROWS)).to_have_count(25)
    expect(page.get_by_label("Data od")).to_have_value("")
    expect(page.get_by_label("Liga", exact=True)).to_have_value("")


def test_the_only_mine_filter_keeps_the_matches_the_user_is_in(vue_ui, world):
    mine = vue_ui.page("second")
    mine.goto(f"/matches?level={FILTER_LEVEL}")
    expect(mine.locator(ROWS)).to_have_count(3)
    mine.get_by_label("Tylko moje").check()
    apply_filters(mine)
    expect(mine).to_have_url(re.compile(r"mine=1"))
    expect(mine.locator(ROWS)).to_have_count(3)

    other = vue_ui.page("referee")
    other.goto(f"/matches?level={FILTER_LEVEL}&mine=1")
    expect(other.get_by_label("Tylko moje")).to_be_checked()
    expect(other.get_by_role("heading", name="Brak meczów dla wybranych filtrów")).to_be_visible()


def test_pagination_keeps_the_filters_and_back_returns_to_the_previous_page(vue_ui, world):
    page = vue_ui.page("admin")
    page.goto("/matches")
    # The league options arrive with the list; a select clicked before that does not open its menu.
    expect(page.locator(ROWS).first).to_be_visible()
    page.evaluate("window.__bez_przeladowania = true")
    choose(page, "Liga", PAGINATION_LEVEL)
    apply_filters(page)
    expect(page.get_by_text("Liczba meczów: 27")).to_be_visible()
    expect(page.locator(ROWS)).to_have_count(25)
    expect(page.locator(ROWS).first).to_contain_text("Gospodarz 26")

    page.get_by_role("button", name="2", exact=True).click()
    expect(page).to_have_url(re.compile(r"page=2"))
    expect(page).to_have_url(re.compile(r"level=Liga(\+|%20)Paginacyjna"))
    expect(page.locator(ROWS)).to_have_count(2)
    expect(page.locator(ROWS).first).to_contain_text("Gospodarz 01")
    assert page.evaluate("window.__bez_przeladowania === true")

    page.get_by_role("button", name="1", exact=True).click()
    expect(page.locator(ROWS)).to_have_count(25)
    page.get_by_role("button", name="2", exact=True).click()
    expect(page.locator(ROWS)).to_have_count(2)
    page.go_back()
    expect(page).not_to_have_url(re.compile(r"page=2"))
    expect(page.locator(ROWS)).to_have_count(25)

    page.goto(f"/matches?level={PAGINATION_LEVEL}&page=2")
    expect(page.locator(ROWS)).to_have_count(2)
    expect(page.get_by_label("Liga", exact=True)).to_have_value(PAGINATION_LEVEL)


def test_the_match_list_is_a_list_of_cards_that_fit_a_phone_and_its_filters_work(vue_ui, world):
    page = vue_ui.page("admin", mobile=True)
    page.goto(f"/matches?level={FILTER_LEVEL}")
    expect(page.locator(ROWS)).to_have_count(3)
    result = overflow(page)
    assert result["scroll"] <= result["client"] and not result["bad"], result
    for card in page.locator(ROWS).all():
        box = card.bounding_box()
        assert box["x"] >= 0 and box["x"] + box["width"] <= 391, box

    page.get_by_role("button", name="Pokaż filtry").click()
    choose(page, "Liga", PAGINATION_LEVEL)
    apply_filters(page)
    expect(page.locator(ROWS)).to_have_count(25)
    result = overflow(page)
    assert result["scroll"] <= result["client"] and not result["bad"], result

    page.goto(f"/matches?level={FILTER_LEVEL}")
    page.locator(ROWS).first.tap()
    expect(page).to_have_url(re.compile(r"/matches/\d+$"))
    result = overflow(page)
    assert result["scroll"] <= result["client"] and not result["bad"], result


def test_the_clip_library_filters_by_person_category_and_date_and_clears(vue_ui, world):
    page = vue_ui.page("admin")
    page.goto("/clips")
    expect(page.locator(LIBRARY_ROWS).first).to_be_visible()
    page.evaluate("window.__bez_przeladowania = true")
    page.get_by_label("Data meczu od").fill("2030-01-01")  # only the two matches of this module are that late
    apply_filters(page)
    expect(page.locator(LIBRARY_ROWS)).to_have_count(2)
    page.get_by_label("Data meczu od").fill("2030-06-01")
    choose(page, "Kategoria", "aut")
    apply_filters(page)
    expect(page).to_have_url(re.compile(r"since=2030-06-01"))
    expect(page.locator(LIBRARY_ROWS)).to_have_count(1)
    expect(page.locator(LIBRARY_ROWS)).to_contain_text("Klip biblioteki late")
    expect(page.get_by_text("Liczba wyników: 1")).to_be_visible()

    choose(page, "Kategoria", "kroki")
    apply_filters(page)
    expect(page.get_by_text("Brak klipów dla wybranych filtrów.")).to_be_visible()
    page.get_by_role("link", name="Wyczyść").click()
    expect(page).to_have_url(vue_ui.server.base_url + "/clips")
    expect(page.get_by_label("Data meczu od")).to_have_value("")
    expect(page.get_by_label("Kategoria", exact=True)).to_have_value("")
    expect(page.locator(LIBRARY_ROWS).first).to_be_visible()
    assert page.evaluate("window.__bez_przeladowania === true"), "filtering reloaded the page"


def test_the_clip_library_filters_by_person_and_quarter(vue_ui, world):
    page = vue_ui.page("admin")
    page.goto("/clips?since=2030-01-01")
    expect(page.locator(LIBRARY_ROWS)).to_have_count(2)
    choose(page, "Sędzia", re.compile("Kasia"))
    choose(page, "Kwarta", "Q1")
    apply_filters(page)
    expect(page).to_have_url(re.compile(r"person=n"))
    expect(page.locator(LIBRARY_ROWS)).to_have_count(1)
    expect(page.locator(LIBRARY_ROWS)).to_contain_text("Klip biblioteki late")


def test_the_clip_library_is_a_list_of_cards_that_fit_a_phone(vue_ui, world):
    vue_ui.allow("Failed to load resource")  # the placeholder clip files are not playable
    page = vue_ui.page("admin", mobile=True)
    page.goto(f"/clips?match_id={world.early}")
    expect(page.locator(LIBRARY_ROWS)).to_have_count(1)
    result = overflow(page)
    assert result["scroll"] <= result["client"] and not result["bad"], result
    box = page.locator(LIBRARY_ROWS).first.bounding_box()
    assert box["x"] >= 0 and box["x"] + box["width"] <= 391, box
    page.get_by_role("button", name="Pokaż filtry").click()
    choose(page, "Kategoria", "aut")
    apply_filters(page)
    expect(page.get_by_text("Brak klipów dla wybranych filtrów.")).to_be_visible()
    page.get_by_role("button", name="Pokaż filtry").tap()
    page.get_by_role("link", name="Wyczyść").tap()
    expect(page.locator(LIBRARY_ROWS).first).to_be_visible()
    page.locator(f"{LIBRARY_ROWS} a.clip-title").first.tap()
    expect(page).to_have_url(re.compile(r"/clips/\d+"))
    result = overflow(page)
    assert result["scroll"] <= result["client"] and not result["bad"], result
