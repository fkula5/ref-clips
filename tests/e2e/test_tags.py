import re

import pytest
from playwright.sync_api import expect

from tests.e2e.test_describe import open_describe, setup_match


@pytest.fixture()
def dictionary(ui):
    ui.server.remove_tags()
    ids = {"DW": ui.server.add_tag("DW", "Double whistle"), "HD": ui.server.add_tag("HD", "Help defender")}
    yield ids
    ui.server.remove_tags()


def test_tagging_while_describing_with_mouse_and_keyboard(ui, dictionary):
    match_id, _, (c1, c2, _c3) = setup_match(ui)
    page = open_describe(ui, match_id)
    expect(page.locator("#tag-picker .tag-choice")).to_have_count(2)
    dw = page.get_by_label("DW Double whistle")
    page.keyboard.press("1")
    page.locator("#category-select").select_option(label="kroki")
    dw.focus()
    page.keyboard.press("Space")  # ticks the chip instead of toggling the preview
    expect(dw).to_be_checked()
    expect(page.locator("#btn-play")).to_have_text(re.compile("Odtwórz"))
    page.get_by_label("HD Help defender").check()
    page.keyboard.press("Enter")
    expect(page.locator("#describe-position")).to_contain_text("Znacznik 1 z 2")
    assert ui.server.tag_codes(c1) == ["DW", "HD"]
    assert ui.server.tag_codes(c2) == []
    page.keyboard.press("2")
    page.locator("#category-select").select_option(label="aut")
    page.locator("#category-select").evaluate("el => el.blur()")
    page.keyboard.press("Enter")
    expect(page.locator("#describe-list li")).to_have_count(1)
    assert ui.server.tag_codes(c2) == []
    page.goto(f"/clips/{c1}")
    expect(page.locator("#clip-tags .tag-badge")).to_have_text(["DW", "HD"])
    expect(page.locator("#clip-tags .tag-badge").first).to_have_attribute("title", "Double whistle")


def test_editing_the_tags_of_a_described_clip(ui, dictionary):
    match_id, video_id, (c1,) = setup_match(ui, times=(20.0,), official="CC", category="kroki", described=True)
    ui.server.tag_clip(c1, dictionary["DW"])
    page = ui.page("admin")
    page.goto(f"/clips/{c1}")
    expect(page.get_by_label("DW Double whistle")).to_be_checked()
    expect(page.get_by_label("HD Help defender")).not_to_be_checked()
    page.get_by_label("DW Double whistle").uncheck()
    page.get_by_label("HD Help defender").check()
    page.get_by_role("button", name="Zapisz opis").click()
    expect(page.locator("#clip-tags .tag-badge")).to_have_text(["HD"])
    assert ui.server.tag_codes(c1) == ["HD"]
    page.get_by_label("HD Help defender").uncheck()
    page.get_by_role("button", name="Zapisz opis").click()
    expect(page.locator("#clip-tags")).to_have_text("—")
    assert ui.server.tag_codes(c1) == []


def test_a_referee_tags_own_clips_only(ui, dictionary):
    match_id, video_id, (own,) = setup_match(ui, times=(20.0,), author="referee")
    other = ui.server.insert_clip(video_id, 30.0, author="admin", status="new", margin=1.0)
    page = ui.page("referee")
    page.goto(f"/clips/{own}")
    expect(page.locator("#tag-picker")).to_be_visible()
    page.goto(f"/clips/{other}")
    expect(page.locator("#clip-edit")).to_be_visible()
    expect(page.locator("#tag-picker")).to_have_count(0)


def test_tag_chips_are_big_enough_and_fit_on_a_phone(ui, dictionary):
    match_id, _, (c1, _c2, _c3) = setup_match(ui)
    page = open_describe(ui, match_id, mobile=True)
    boxes = [chip.bounding_box() for chip in page.locator("#tag-picker .tag-choice").all()]
    assert len(boxes) == 2 and all(b["height"] >= 44 for b in boxes)
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    page.get_by_label("U1 · Kasia Żółć").tap()
    page.locator("#category-select").select_option(label="aut")
    page.locator("#tag-picker .tag-choice", has_text="HD").tap()
    page.get_by_role("button", name="Zapisz i dalej").tap()
    expect(page.locator("#describe-position")).to_contain_text("Znacznik 1 z 2")
    assert ui.server.tag_codes(c1) == ["HD"]


def test_clips_list_shows_badges_and_filters_by_tags(ui, dictionary):
    match_id, video_id, (a, b, c) = setup_match(ui, times=(20.0, 30.0, 40.0), official="CC", category="kroki",
                                                described=True)
    ui.server.tag_clip(a, dictionary["DW"])
    ui.server.tag_clip(b, dictionary["DW"], dictionary["HD"])
    page = ui.page("coach")
    page.goto(f"/clips?match_id={match_id}")
    expect(page.locator("#clips-list tbody tr")).to_have_count(3)
    expect(page.locator("#clips-list tbody tr .tag-badge")).to_have_text(["DW", "DW", "HD"])
    page.locator("#tag-filter .tag-choice", has_text="DW").click()
    expect(page.locator("#clips-list tbody tr")).to_have_count(2)
    expect(page).to_have_url(re.compile(rf"tag={dictionary['DW']}"))
    page.locator("#tag-filter .tag-choice", has_text="HD").click()
    expect(page.locator("#clips-list tbody tr")).to_have_count(1)
    expect(page).to_have_url(re.compile(rf"tag={dictionary['DW']}.*tag={dictionary['HD']}|tag={dictionary['HD']}.*tag={dictionary['DW']}"))
    page.reload()
    expect(page.locator("#clips-list tbody tr")).to_have_count(1)
    expect(page.get_by_label("HD")).to_be_checked()


def test_admin_adds_renames_and_deletes_a_tag(ui):
    ui.server.remove_tags()
    ui.allow("status of 422")
    page = ui.page("coach")
    page.goto("/admin/tags")
    expect(page.locator(".admin-tabs a.active")).to_have_text("Tagi")
    page.locator("#new-tag input[name=code]").fill("dw")
    page.locator("#new-tag input[name=name]").fill("Double whistle")
    page.get_by_role("button", name="Dodaj tag").click()
    expect(page.locator("#admin-notice")).to_contain_text("Dodano tag DW")
    row = page.locator("tr[data-tag=DW]")
    expect(row.locator("input[name=code]")).to_have_value("DW")
    row.locator("input[name=name]").fill("Podwójny gwizdek")
    row.get_by_role("button", name="Zapisz").click()
    expect(page.locator("tr[data-tag=DW] input[name=name]")).to_have_value("Podwójny gwizdek")
    page.locator("#new-tag input[name=code]").fill("D W")
    page.locator("#new-tag input[name=name]").fill("Zły")
    page.get_by_role("button", name="Dodaj tag").click()
    expect(page.locator("#admin-error")).to_contain_text("tylko litery")
    dialogs = []
    page.on("dialog", lambda d: (dialogs.append(d.message), d.accept()))
    page.locator("tr[data-tag=DW]").get_by_role("button", name="Usuń").click()
    expect(page.locator("#admin-notice")).to_contain_text("Usunięto tag DW")
    assert dialogs and "DW" in dialogs[0]
    ui.server.remove_tags()
