"""The recording page on the Vue host: arrow keys, frame step, speed, Space, the help, seeking by a marker in the list
and on the timeline, and the phone layout (the keyboard and seeking part of the removed test_player.py).
"""
import re

import pytest
from playwright.sync_api import Page, expect

from tests.e2e.test_vue_player import VIDEO, marker_heading, open_recording, seek_to, wait_ready


def wait_time(page: Page, seconds: float, tolerance: float = 0.2) -> None:
    page.wait_for_function(f"Math.abs({VIDEO}.currentTime - {seconds}) <= {tolerance}")


def rate_label(page: Page):
    return page.get_by_role("combobox", name="Prędkość odtwarzania")


def test_arrow_keys_seek_by_1_and_5_s_and_comma_and_period_step_one_frame(vue_ui):
    page, *_ = open_recording(vue_ui)
    page.evaluate(f"{VIDEO}.pause()")
    seek_to(page, 20)
    page.keyboard.press("ArrowRight")
    wait_time(page, 21)
    page.keyboard.press("Shift+ArrowRight")
    wait_time(page, 26)
    page.keyboard.press("ArrowLeft")
    wait_time(page, 25)
    page.keyboard.press("Shift+ArrowLeft")
    wait_time(page, 20)

    page.keyboard.press(".")  # one frame at 25 fps is 0.04 s
    wait_time(page, 20.04, 0.02)
    page.keyboard.press(".")
    wait_time(page, 20.08, 0.02)
    page.keyboard.press(",")
    wait_time(page, 20.04, 0.02)
    assert page.evaluate(f"{VIDEO}.paused") is True

    page.evaluate(f"{VIDEO}.play()")  # a frame step stops a running recording
    page.wait_for_function(f"!{VIDEO}.paused")
    page.keyboard.press(".")
    page.wait_for_function(f"{VIDEO}.paused")


def test_the_frame_buttons_step_the_recording_too(vue_ui):
    page, *_ = open_recording(vue_ui)
    page.evaluate(f"{VIDEO}.pause()")
    seek_to(page, 20)
    page.get_by_role("button", name="Klatka naprzód (.)").click()
    wait_time(page, 20.04, 0.02)
    page.get_by_role("button", name="Klatka wstecz (,)").click()
    wait_time(page, 20, 0.02)


def test_bracket_keys_change_the_speed_within_its_limits_and_space_toggles_playback(vue_ui):
    page, *_ = open_recording(vue_ui)
    page.evaluate(f"{VIDEO}.pause()")
    speed = rate_label(page)
    expect(speed).to_have_value("1×")
    page.keyboard.press("[")
    expect(speed).to_have_value("0.75×")
    assert page.evaluate(f"{VIDEO}.playbackRate") == 0.75
    page.keyboard.press("]")
    page.keyboard.press("]")
    expect(speed).to_have_value("1.25×")
    assert page.evaluate(f"{VIDEO}.playbackRate") == 1.25
    for _ in range(6):
        page.keyboard.press("]")
    expect(speed).to_have_value("2×")
    assert page.evaluate(f"{VIDEO}.playbackRate") == 2
    for _ in range(8):
        page.keyboard.press("[")
    expect(speed).to_have_value("0.25×")
    assert page.evaluate(f"{VIDEO}.playbackRate") == 0.25

    page.keyboard.press(" ")
    page.wait_for_function(f"!{VIDEO}.paused")
    page.keyboard.press(" ")
    page.wait_for_function(f"{VIDEO}.paused")


def test_the_help_opens_with_the_question_mark_or_the_button_and_closes_with_escape(vue_ui):
    page, *_ = open_recording(vue_ui)
    help_text = page.get_by_text("szybkie cięcie")
    expect(help_text).to_have_count(0)
    page.keyboard.press("?")
    expect(help_text).to_be_visible()
    expect(page.get_by_text("klatka", exact=True)).to_be_visible()
    page.keyboard.press("Escape")
    expect(help_text).to_have_count(0)

    button = page.get_by_role("button", name="Skróty klawiszowe")
    button.click()
    expect(help_text).to_be_visible()
    expect(button).to_have_attribute("aria-expanded", "true")
    button.click()
    expect(help_text).to_have_count(0)


def test_clicking_a_marker_in_the_list_and_the_timeline_seeks(vue_ui, vue_server):
    page, _, video_id = open_recording(vue_ui)
    vue_server.insert_clip(video_id, 33.0, described=True)
    vue_server.set_mark(video_id, "Q1", 5.0)
    page.reload()
    wait_ready(page)
    seek_to(page, 1)
    item = page.locator(".q-item").filter(has_text="Q1 0:28 od początku kwarty")
    expect(item).to_have_count(1)
    item.get_by_role("button", name="Przewiń").click()
    wait_time(page, 33)

    timeline = page.locator(".timeline")
    expect(timeline.locator(".timeline-point")).to_have_count(2)  # the quarter start and the marker
    seek_to(page, 1)
    timeline.get_by_role("button", name=re.compile("^0:33")).click()
    wait_time(page, 33)
    seek_to(page, 1)
    timeline.get_by_role("button", name="Początek Q1, 0:05").click()
    wait_time(page, 5)

    timeline.scroll_into_view_if_needed()
    box = timeline.bounding_box()
    page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] * 0.5)
    duration = page.evaluate(f"{VIDEO}.duration")
    wait_time(page, duration / 2, 1.5)


@pytest.mark.xfail(strict=True, reason="a clicked timeline slider keeps the arrow keys: they move it by 1% of the "
                   "recording instead of seeking 1 s / 5 s with Shift (isTypingTarget treats input[type=range] as a text field)")
def test_arrow_keys_still_seek_after_the_timeline_was_clicked(vue_ui):
    page, *_ = open_recording(vue_ui)
    page.evaluate(f"{VIDEO}.pause()")
    timeline = page.locator(".timeline")
    timeline.scroll_into_view_if_needed()
    box = timeline.bounding_box()
    page.mouse.click(box["x"] + box["width"] * 0.4, box["y"] + box["height"] * 0.5)
    page.wait_for_function(f"{VIDEO}.currentTime > 15")
    seek_to(page, 20)
    page.keyboard.press("ArrowRight")
    wait_time(page, 21)
    page.keyboard.press("Shift+ArrowRight")
    wait_time(page, 26)


def test_the_recording_page_fits_a_phone_and_marks_with_a_tap(vue_ui):
    page, _, video_id = open_recording(vue_ui, mobile=True)
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    assert page.locator(".recording-studio video").bounding_box()["width"] <= 390
    button = page.get_by_role("button", name=re.compile("Wytnij −"))
    expect(button).to_be_visible()
    button.tap()
    expect(marker_heading(page, 1)).to_be_visible()
    assert len(vue_ui.server.clips_of(video_id)) == 1
