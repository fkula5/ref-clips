"""The describe queue on the Vue host: the keyboard flow, the queue list, deleting a marker, re-cutting and the
"everything described" state (the Vue counterpart of test_describe.py)."""
import re

import pytest
from playwright.sync_api import expect

from tests.e2e.test_mobile import overflow

PREVIEW = "document.querySelector('video')"


def setup_match(vue_server, times=(20.0, 30.0, 40.0), *, content="Q1,Q2", **clip_kwargs):
    match_id = vue_server.make_match(officials=(("CC", "referee"), ("U1", "Kasia Żółć"), ("U2", "second")))
    video_id = vue_server.make_ready_video(match_id, content=content)
    for period, at in (("Q1", 5.0), ("Q2", 35.0)):
        vue_server.set_mark(video_id, period, at)
    clip_ids = [vue_server.insert_clip(video_id, t, status="new", margin=1.0, **clip_kwargs) for t in times]
    return match_id, video_id, clip_ids


def open_describe(vue_ui, match_id, query=""):
    page = vue_ui.page("admin")
    page.goto(f"/matches/{match_id}/describe{query}")
    expect(page.get_by_role("heading", name="Opisywanie znaczników", level=1)).to_be_visible()
    return page


def test_describing_three_markers_from_the_keyboard(vue_ui, vue_server):
    match_id, video_id, (c1, c2, c3) = setup_match(vue_server)
    page = open_describe(vue_ui, match_id)
    expect(page.locator("#describe-position")).to_have_text("Znacznik 1 z 3")
    expect(page.locator(".describe-list li")).to_have_count(3)
    expect(page.get_by_text("Enter zapisz i dalej")).to_be_visible()

    page.keyboard.press("1")
    expect(page.get_by_label("Sędzia", exact=True)).to_have_value(re.compile("CC"))
    page.keyboard.press("k")
    expect(page.get_by_label("Kategoria", exact=True)).to_be_focused()
    page.keyboard.type("kroki")
    page.keyboard.press("Enter")  # picks the highlighted option of the open menu
    expect(page.get_by_label("Kategoria", exact=True)).to_have_value(re.compile("kroki"))
    page.keyboard.press("Enter")  # menu closed: saves and goes on
    expect(page.locator("#describe-position")).to_have_text("Znacznik 1 z 2")
    expect(page.locator(".describe-list li")).to_have_count(2)
    first = vue_server.clip(c1)
    assert first.described_at is not None and first.official_id and first.category_id and not first.whole_team

    page.keyboard.press("2")
    expect(page.get_by_label("Sędzia", exact=True)).to_have_value(re.compile("U1"))
    page.get_by_label("Kategoria", exact=True).click()
    page.get_by_role("option", name="aut", exact=True).click()
    expect(page.get_by_label("Kategoria", exact=True)).to_have_value(re.compile("aut"))
    page.keyboard.press("Escape")
    page.evaluate("document.activeElement.blur()")
    page.keyboard.press("Enter")  # Enter on the page, no field focused
    expect(page.locator(".describe-list li")).to_have_count(1)
    assert vue_server.clip(c2).described_at is not None

    page.keyboard.press("0")
    expect(page.get_by_label("Sędzia", exact=True)).to_have_value(re.compile("Cały zespół"))
    page.keyboard.press("d")
    expect(page.get_by_label("Opis", exact=True)).to_be_focused()
    page.keyboard.type("Zdarzenie 123 w 0 minucie")
    expect(page.get_by_label("Opis", exact=True)).to_have_value("Zdarzenie 123 w 0 minucie")
    expect(page.get_by_label("Sędzia", exact=True)).to_have_value(re.compile("Cały zespół"))
    page.get_by_label("Kategoria", exact=True).click()
    page.get_by_role("option", name="inne", exact=True).click()
    page.get_by_label("Opis", exact=True).press("Enter")  # a multiline field keeps Enter for a new line
    expect(page.get_by_label("Opis", exact=True)).to_have_value("Zdarzenie 123 w 0 minucie\n")
    assert vue_server.clip(c3).described_at is None
    page.get_by_label("Opis", exact=True).press("Control+Enter")
    expect(page.locator("#all-described")).to_be_visible()
    last = vue_server.clip(c3)
    assert last.whole_team and last.official_id is None and last.description.startswith("Zdarzenie 123 w 0 minucie")
    expect(page.get_by_role("link", name="Klipy meczu")).to_be_visible()
    expect(page.get_by_role("link", name=re.compile("Odtwarzacz: "))).to_have_attribute("href", f"/recordings/{video_id}")


def test_shortcuts_do_not_work_in_text_fields(vue_ui, vue_server):
    match_id, _, _ = setup_match(vue_server)
    page = open_describe(vue_ui, match_id)
    page.get_by_label("Opis", exact=True).click()
    page.keyboard.type("1230 k d r ")
    expect(page.get_by_label("Opis", exact=True)).to_have_value("1230 k d r ")
    expect(page.get_by_label("Sędzia", exact=True)).not_to_have_value(re.compile("CC"))
    page.get_by_label("Opis", exact=True).evaluate("el => el.blur()")
    page.keyboard.press("Enter")  # nothing chosen yet: the form refuses and stays on the clip
    expect(page.locator("#describe-position")).to_have_text("Znacznik 1 z 3")


def test_skip_jump_and_delete_marker_asks_for_confirmation(vue_ui, vue_server):
    match_id, video_id, (c1, c2, c3) = setup_match(vue_server)
    page = open_describe(vue_ui, match_id)
    page.get_by_role("button", name="Pomiń i przejdź dalej").click()
    expect(page.locator("#describe-position")).to_have_text("Znacznik 2 z 3")
    assert vue_server.clip(c1).described_at is None
    page.get_by_role("button", name="Pomiń i przejdź dalej").click()
    page.get_by_role("button", name="Pomiń i przejdź dalej").click()
    expect(page.locator("#describe-position")).to_have_text("Znacznik 1 z 3")

    page.locator(".describe-list li", has_text="0:40").get_by_role("link").click()
    expect(page.locator("#describe-position")).to_have_text("Znacznik 3 z 3")
    expect(page.locator(".describe-list li.current")).to_contain_text("0:40")

    page.get_by_role("button", name="Usuń znacznik").click()
    expect(page.get_by_text("Usunąć ten znacznik razem z klipem?")).to_be_visible()
    page.get_by_role("button", name="Anuluj").click()
    expect(page.get_by_text("Usunąć ten znacznik razem z klipem?")).to_have_count(0)
    assert vue_server.clip(c3) is not None

    page.get_by_role("button", name="Usuń znacznik").click()
    page.get_by_role("dialog").get_by_role("button", name="Usuń znacznik").click()
    expect(page.locator(".describe-list li")).to_have_count(2)
    assert vue_server.clip(c3) is None
    expect(page.locator(".describe-list li.current")).to_contain_text("0:20")  # wraps to the first clip left


def test_deleting_the_last_marker_shows_the_finished_state(vue_ui, vue_server):
    match_id, _, (clip,) = setup_match(vue_server, times=(20.0,))
    page = open_describe(vue_ui, match_id)
    page.get_by_role("button", name="Usuń znacznik").click()
    page.get_by_role("dialog").get_by_role("button", name="Usuń znacznik").click()
    expect(page.locator("#all-described")).to_be_visible()
    assert vue_server.clip(clip) is None


def test_cut_error_offers_recut_unless_the_clip_is_out_of_the_recording(vue_ui, vue_server):
    match_id, video_id, _ = setup_match(vue_server, times=(20.0,))
    failed = vue_server.insert_clip(video_id, 25.0, status="error", error="ffmpeg się wywrócił", margin=1.0)
    outside = vue_server.insert_clip(video_id, 45.0, status="error", error="Moment poza nagraniem: 9:00", margin=1.0)
    page = open_describe(vue_ui, match_id, f"?clip={outside}")
    expect(page.locator(".error-banner")).to_contain_text("Moment poza nagraniem")
    expect(page.get_by_role("button", name="Wytnij ponownie")).to_have_count(0)
    expect(page.get_by_role("button", name="Usuń znacznik")).to_be_visible()

    page.locator(".describe-list li", has_text="0:25").get_by_role("link").click()
    expect(page.locator(".error-banner")).to_contain_text("ffmpeg się wywrócił")
    page.get_by_role("button", name="Wytnij ponownie").click()
    expect(page.get_by_role("button", name="Wytnij ponownie")).to_have_count(0)
    expect(page.get_by_text("Klip czeka na wycięcie")).to_be_visible()
    assert vue_server.clip(failed).status in ("queued", "cut")


def test_the_draft_preview_stops_at_the_end_of_the_clip_and_space_and_r_drive_it(vue_ui, vue_server):
    match_id, _, (c1, _) = setup_match(vue_server, times=(20.0, 45.0))
    page = open_describe(vue_ui, match_id, f"?clip={c1}")
    expect(page.get_by_text("Klip czeka na wycięcie")).to_be_visible()
    page.wait_for_function(f"{PREVIEW}.readyState >= 1")
    page.wait_for_function(f"Math.abs({PREVIEW}.currentTime - 19) < 0.3")  # start = marker - 1 s margin
    assert page.evaluate(f"{PREVIEW}.paused")
    page.keyboard.press(" ")
    page.wait_for_function(f"!{PREVIEW}.paused")
    page.keyboard.press(" ")
    page.wait_for_function(f"{PREVIEW}.paused")
    page.keyboard.press(" ")
    page.wait_for_function(f"{PREVIEW}.paused && {PREVIEW}.currentTime >= 20.9", timeout=15_000)
    assert page.evaluate(f"{PREVIEW}.currentTime") < 21.6, "the preview ran past the end of the clip"
    page.keyboard.press(" ")
    page.wait_for_function(f"!{PREVIEW}.paused && {PREVIEW}.currentTime < 20.5")
    page.keyboard.press("r")
    page.wait_for_function(f"{PREVIEW}.currentTime < 20.2")


def test_the_queue_follows_a_recording_scope(vue_ui, vue_server):
    match_id, video_id, (c1, c2) = setup_match(vue_server, times=(20.0, 30.0))
    other = vue_server.make_ready_video(match_id, label="Druga połowa")
    vue_server.insert_clip(other, 10.0, status="new", margin=1.0)
    page = open_describe(vue_ui, match_id, f"?video_id={video_id}")
    expect(page.locator(".describe-list li")).to_have_count(2)
    page.locator(".describe-list li", has_text="0:30").get_by_role("link").click()
    expect(page).to_have_url(re.compile(rf"clip={c2}"))
    expect(page).to_have_url(re.compile(rf"video_id={video_id}"))
    page.get_by_role("button", name="Usuń znacznik").click()
    page.get_by_role("dialog").get_by_role("button", name="Usuń znacznik").click()
    expect(page.locator(".describe-list li")).to_have_count(1)  # the other recording's marker stays out


@pytest.mark.parametrize("width", (320, 390))
def test_the_describe_screen_fits_a_phone(vue_ui, vue_server, width):
    match_id, _, _ = setup_match(vue_server)
    page = vue_ui.page("admin", mobile=True, viewport={"width": width, "height": 844})
    page.goto(f"/matches/{match_id}/describe")
    expect(page.locator(".describe-list li")).to_have_count(3)
    result = overflow(page)
    assert result["scroll"] <= result["client"] and not result["bad"], result
