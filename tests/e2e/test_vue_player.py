"""The recording page on the Vue host: keyboard shortcuts Q, Z, Backspace, M, F and who may mark
(ported from test_player.py). The page is /recordings/{id}.
"""
import re

import pytest
from playwright.sync_api import Page, expect

from tests.e2e.support import press_together

VIDEO = "document.querySelector('.recording-studio video')"


# `page.evaluate` has no timeout of its own: a media promise that never settles hangs until the whole run is killed.
PLAY = """video => Promise.race([video.play(), new Promise((_, reject) => setTimeout(() => reject(new Error(
    `play did not start: readyState ${video.readyState}, networkState ${video.networkState}`)), 15000))])"""


def play(page: Page, video: str = VIDEO) -> None:
    page.evaluate(f"({PLAY})({video})")


def seek_to(page: Page, seconds: float) -> None:
    # Asked again when `seeked` does not come, and on whichever element the page has by then.
    page.evaluate(f"""async () => {{
        let v;
        for (let attempt = 0; attempt < 3; attempt++) {{
            v = {VIDEO};
            const seeked = new Promise(resolve => v.addEventListener('seeked', () => resolve(true), {{once: true}}));
            v.currentTime = {seconds};
            if (await Promise.race([seeked, new Promise(resolve => setTimeout(resolve, 5000, false))])) return;
        }}
        throw new Error(`seek did not finish: readyState ${{v.readyState}}, networkState ${{v.networkState}}, ` +
            `seeking ${{v.seeking}}, currentTime ${{v.currentTime}}`);
    }}""")


def open_recording(vue_ui, role="admin", *, content="Q1,Q2", mobile=False) -> tuple[Page, int, int]:
    server = vue_ui.server
    match_id = server.make_match()
    video_id = server.make_ready_video(match_id, content=content)
    page = vue_ui.page(role, mobile=mobile)
    page.goto(f"/recordings/{video_id}")
    wait_ready(page)
    return page, match_id, video_id


def wait_ready(page: Page) -> None:
    page.wait_for_function(f"() => {VIDEO} && {VIDEO}.readyState >= 1 && {VIDEO}.duration > 0")
    expect(page.locator(".studio-clock")).to_contain_text("/ 0:50")  # the shortcuts ignore keys until the duration is known


def marker_heading(page: Page, count: int):
    return page.get_by_role("heading", name=f"Znaczniki ({count})")


def period_row(page: Page, period: str):
    return page.locator(".period-list li").filter(has=page.locator("strong", has_text=re.compile(f"^{period}$")))


def test_q_sets_the_quarter_starts_in_order_and_refuses_a_wrong_order(vue_ui):
    vue_ui.allow("status of 422")
    page, _, video_id = open_recording(vue_ui)
    expect(page.get_by_text("Do ustawienia: Q1, Q2.")).to_be_visible()
    expect(page.get_by_role("button", name="Początek Q1 (Q)")).to_be_visible()

    seek_to(page, 10)
    page.keyboard.press("q")
    expect(page.get_by_text("Początek Q1 ustawiony w 0:10.")).to_be_visible()
    expect(period_row(page, "Q1")).to_contain_text("0:10")
    expect(page.get_by_text("Do ustawienia: Q2.")).to_be_visible()
    expect(page.get_by_role("button", name="Początek Q2 (Q)")).to_be_visible()

    seek_to(page, 30)
    page.keyboard.press("q")
    expect(period_row(page, "Q2")).to_contain_text("0:30")
    expect(page.get_by_text("Do ustawienia:")).to_have_count(0)
    expect(page.get_by_role("button", name=re.compile(r"Początek Q\d \(Q\)"))).to_have_count(0)
    marks = vue_ui.server.marks_of(video_id)
    assert abs(marks["Q1"] - 10) < 0.6 and abs(marks["Q2"] - 30) < 0.6, marks

    seek_to(page, 12)
    period_row(page, "Q1").get_by_role("button", name="Przestaw").click()
    expect(period_row(page, "Q1")).to_contain_text("0:12")
    seek_to(page, 40)
    period_row(page, "Q1").get_by_role("button", name="Przestaw").click()
    expect(page.get_by_role("alert").filter(has_text="Q1 nie może zaczynać się po Q2")).to_be_visible()
    expect(period_row(page, "Q1")).to_contain_text("0:12")

    period_row(page, "Q1").get_by_role("button", name=re.compile("Przewiń do początku Q1")).click()
    page.wait_for_function(f"() => Math.abs({VIDEO}.currentTime - 12) < 0.2")


def test_z_marks_during_playback_a_double_press_is_one_marker_and_backspace_undoes(vue_ui):
    vue_ui.allow("status of 404")
    page, _, video_id = open_recording(vue_ui)
    expect(page.get_by_text("Brak znaczników.")).to_be_visible()
    seek_to(page, 12)
    play(page)
    page.wait_for_function(f"() => !{VIDEO}.paused && {VIDEO}.currentTime > 12.5")
    page.keyboard.press("z")
    expect(page.get_by_text(re.compile(r"Znacznik zapisany w 0:1[2-4]"))).to_be_visible()
    expect(marker_heading(page, 1)).to_be_visible()
    assert page.evaluate(f"{VIDEO}.paused") is False  # marking does not stop the recording
    clips = vue_server_clips(vue_ui, video_id)
    assert len(clips) == 1 and 12.4 < clips[0].time_sec < 14.5 and clips[0].described_at is None
    expect(page.locator(".q-item").filter(has_text="Do opisania")).to_have_count(1)
    expect(page.locator(".q-item").filter(has_text="Kwarta nieustalona")).to_have_count(1)

    vue_ui.server.wait_marker_window_over(page, video_id)  # the protection window of the first marker
    seek_to(page, 20)
    press_together(page, "z")  # two presses in one browser task: they must produce one marker
    vue_ui.server.wait_marker_window_over(page, video_id)
    expect(marker_heading(page, 2)).to_be_visible()
    assert len(vue_server_clips(vue_ui, video_id)) == 2

    page.keyboard.press("Backspace")
    expect(page.get_by_text("Ostatni nieopisany znacznik został cofnięty.")).to_be_visible()
    expect(marker_heading(page, 1)).to_be_visible()
    assert [round(c.time_sec) for c in vue_server_clips(vue_ui, video_id)] == [13]
    page.keyboard.press("Backspace")
    expect(marker_heading(page, 0)).to_be_visible()
    page.keyboard.press("Backspace")
    expect(page.get_by_role("alert").filter(has_text="Nie masz nieopisanego znacznika")).to_be_visible()
    assert vue_server_clips(vue_ui, video_id) == []


def vue_server_clips(vue_ui, video_id: int):
    return vue_ui.server.clips_of(video_id)


def test_m_opens_a_note_that_swallows_shortcuts_and_saves_a_described_marker(vue_ui):
    page, _, video_id = open_recording(vue_ui)
    seek_to(page, 25)
    play(page)
    page.wait_for_function(f"() => !{VIDEO}.paused")
    page.keyboard.press("m")
    note = page.get_by_label("Notatka do znacznika")
    expect(note).to_be_focused()
    page.wait_for_function(f"() => {VIDEO}.paused")

    page.keyboard.type("zqm[]?., f")  # shortcuts must not fire while typing
    expect(note).to_have_value("zqm[]?., f")
    page.wait_for_timeout(300)
    assert vue_server_clips(vue_ui, video_id) == [] and vue_ui.server.marks_of(video_id) == {}
    assert page.evaluate("!document.fullscreenElement")
    expect(page.get_by_text("szybkie cięcie")).to_have_count(0)  # "?" did not open the help
    assert page.evaluate(f"{VIDEO}.playbackRate") == 1

    note.fill("Roman kroki")
    page.keyboard.press("Enter")
    expect(note).to_have_count(0)
    expect(page.get_by_text("Znacznik z notatką zapisany.")).to_be_visible()
    expect(marker_heading(page, 1)).to_be_visible()
    item = page.locator(".q-item").filter(has_text="kroki")
    expect(item).to_contain_text("CC")
    expect(item).to_contain_text("Roman Sędzia")
    clip = vue_server_clips(vue_ui, video_id)[0]
    assert clip.official_id and clip.category_id and 24.5 < clip.time_sec < 27

    page.keyboard.press("m")
    expect(note).to_be_focused()
    page.keyboard.type("jakaś notatka")
    page.keyboard.press("Escape")
    expect(note).to_have_count(0)
    assert len(vue_server_clips(vue_ui, video_id)) == 1

    page.keyboard.press("?")
    expect(page.get_by_text("szybkie cięcie")).to_be_visible()
    page.keyboard.press("?")
    expect(page.get_by_text("szybkie cięcie")).to_have_count(0)


def test_f_toggles_fullscreen_of_the_whole_studio_so_marking_still_works(vue_ui):
    page, _, video_id = open_recording(vue_ui)
    page.keyboard.press("f")
    page.wait_for_function("() => document.fullscreenElement && document.fullscreenElement.classList.contains('recording-studio')")
    expect(page.get_by_role("button", name=re.compile("Wytnij −"))).to_be_visible()
    page.keyboard.press("z")
    expect(page.get_by_text(re.compile("Znacznik zapisany w"))).to_be_visible()
    assert len(vue_server_clips(vue_ui, video_id)) == 1
    page.keyboard.press("f")
    page.wait_for_function("() => !document.fullscreenElement")


def test_a_referee_outside_the_crew_sees_the_recording_but_cannot_mark(vue_ui):
    match_id = vue_ui.server.make_match()
    video_id = vue_ui.server.make_ready_video(match_id, content="Q1,Q2")
    page = vue_ui.page("outsider")
    writes = []
    page.on("request", lambda r: writes.append(r.url) if r.method in ("POST", "PUT", "DELETE") else None)

    page.goto(f"/matches/{match_id}")
    expect(page.get_by_role("heading", name="Nagrania")).to_be_visible()
    page.get_by_role("link", name="Otwórz analizę").click()
    expect(page).to_have_url(re.compile(rf"/recordings/{video_id}$"))
    wait_ready(page)
    play(page)
    page.wait_for_function(f"() => {VIDEO}.currentTime > 0.3")
    expect(page.get_by_role("button", name=re.compile(r"Wytnij|Cofnij znacznik|Znacznik z notatką|Początek Q\d \(Q\)"))
           ).to_have_count(0)
    expect(page.get_by_role("button", name=re.compile("Przestaw|Ustaw tutaj"))).to_have_count(0)
    expect(page.get_by_text("Do ustawienia: Q1, Q2.")).to_be_visible()  # they still see what is missing
    expect(page.get_by_text("Brak znaczników.")).to_be_visible()
    page.keyboard.press("?")
    expect(page.get_by_text("szybkie cięcie")).to_be_visible()

    for key in ("z", "m", "q", "Backspace"):
        page.keyboard.press(key)
    page.wait_for_timeout(500)
    assert not [url for url in writes if "/api/" in url], writes
    expect(page.get_by_label("Notatka do znacznika")).to_have_count(0)
    expect(marker_heading(page, 0)).to_be_visible()
    assert vue_server_clips(vue_ui, video_id) == [] and vue_ui.server.marks_of(video_id) == {}


@pytest.mark.parametrize("role", ["referee", "coach"])
def test_the_crew_referee_and_a_coach_have_the_marking_buttons(vue_ui, role):
    page, _, video_id = open_recording(vue_ui, role)
    expect(page.get_by_role("button", name="Znacznik z notatką (M)")).to_be_visible()
    expect(page.get_by_role("button", name="Początek Q1 (Q)")).to_be_visible()
    page.get_by_role("button", name=re.compile("Wytnij −")).click()
    expect(marker_heading(page, 1)).to_be_visible()
    assert len(vue_server_clips(vue_ui, video_id)) == 1
