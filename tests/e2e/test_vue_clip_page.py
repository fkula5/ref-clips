"""The clip page on the Vue host: the cut file and its length, the quarter text, neighbours that follow the filters,
the link to the full recording, saving a description and the re-cut and download after a change (the Vue counterpart
of the removed test_clip.py and the clip-page part of test_clips_tab.py).
"""
import re

import pytest
from playwright.sync_api import Page, expect

CLIP_VIDEO = "document.querySelector('video-player video')"


def cut_clip(vue_ui, time_sec, *, marks=(("Q1", 10.0), ("Q2", 40.0)), role="admin", mobile=False):
    server = vue_ui.server
    match_id = server.make_match()
    video_id = server.make_ready_video(match_id, content="Q1,Q2")
    for period, at in marks:
        server.set_mark(video_id, period, at)
    clip_id = server.create_clip(video_id, time_sec)
    page = vue_ui.page(role, mobile=mobile)
    page.goto(f"/clips/{clip_id}")
    return page, match_id, video_id, clip_id


def wait_clip_ready(page: Page) -> None:
    # the page polls while the worker cuts and swaps the player in by itself
    expect(page.locator("video-player video")).to_be_visible(timeout=60_000)
    page.wait_for_function(f"{CLIP_VIDEO}.readyState >= 1 && {CLIP_VIDEO}.duration > 0")


def download_name(page: Page) -> str:
    with page.expect_download() as download:
        page.get_by_role("link", name="Pobierz MP4").click()
    return download.value.suggested_filename


def edit_description(page: Page, *, official: str, category: str, custom: str | None = None) -> None:
    page.get_by_role("button", name="Edytuj opis").click()
    page.get_by_label("Sędzia", exact=True).click()
    page.get_by_role("option", name=official, exact=True).click()
    page.get_by_label("Kategoria", exact=True).click()
    page.get_by_role("option", name=category, exact=True).click()
    if custom is not None:
        page.get_by_label("Nazwa własnej kategorii").fill(custom)
    with page.expect_response(lambda r: r.url.endswith("/update") and r.request.method == "POST"):
        page.get_by_role("button", name="Zapisz opis").click()
    expect(page.get_by_role("button", name="Zapisz opis")).to_have_count(0)


def test_the_clip_plays_a_30_s_file_with_the_quarter_and_time_since_its_start(vue_ui):
    page, _, video_id, clip_id = cut_clip(vue_ui, 30.0)  # the file covers 15-45 s; Q1 starts at 10 s
    page.evaluate("window.__bez_przeladowania = true")
    wait_clip_ready(page)
    assert page.evaluate("window.__bez_przeladowania === true"), "waiting for the clip reloaded the page"
    assert abs(page.evaluate(f"{CLIP_VIDEO}.duration") - 30.0) < 0.6
    assert page.evaluate(f"{CLIP_VIDEO}.videoWidth") > 0

    expect(page.locator(".clip-facts")).to_contain_text("Q1 · 0:20 od początku kwarty (czas nagrania)")
    expect(page.get_by_role("heading", level=1)).to_contain_text("0:30")
    expect(page.locator(".state-badge").first).to_have_text("wycięty")
    expect(page.get_by_role("link", name="Pobierz MP4")).to_have_attribute("href", f"/clips/{clip_id}/download")

    page.evaluate(f"{CLIP_VIDEO}.play()")
    page.wait_for_function(f"{CLIP_VIDEO}.currentTime > 0.5")
    page.get_by_role("link", name="Pokaż w pełnym nagraniu").click()
    expect(page).to_have_url(re.compile(rf"/recordings/{video_id}\?t=30$"))
    page.wait_for_function("document.querySelector('.recording-studio video')?.readyState >= 1")
    page.wait_for_function("Math.abs(document.querySelector('.recording-studio video').currentTime - 30) < 0.5")


def test_a_clip_near_the_recording_start_is_shorter_and_its_quarter_is_unknown(vue_ui):
    page, *_ = cut_clip(vue_ui, 5.0, marks=())  # 0-20 s: the margin before is clipped to the recording start
    wait_clip_ready(page)
    assert abs(page.evaluate(f"{CLIP_VIDEO}.duration") - 20.0) < 0.6
    expect(page.locator(".clip-facts")).to_contain_text("kwarta nieustalona")


def test_a_clip_fits_a_phone(vue_ui):
    page, *_ = cut_clip(vue_ui, 30.0, mobile=True)
    wait_clip_ready(page)
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    assert page.locator("video-player video").bounding_box()["width"] <= 390
    assert abs(page.evaluate(f"{CLIP_VIDEO}.duration") - 30.0) < 0.6


def six_clips(vue_ui):
    """CC = Roman (account), U1 = Kasia, U2 = Ula (account); quarters at 5 s and 35 s."""
    server = vue_ui.server
    match_id = server.make_match(officials=(("CC", "referee"), ("U1", "Kasia Żółć"), ("U2", "second")))
    video_id = server.make_ready_video(match_id, content="Q1,Q2")
    server.set_mark(video_id, "Q1", 5.0)
    server.set_mark(video_id, "Q2", 35.0)
    ins = server.insert_clip
    ids = {
        "k1": ins(video_id, 10, official="CC", category="kroki", described=True, description="Przekroczenie linii", file=True),
        "n1": ins(video_id, 15, status="new"),
        "a1": ins(video_id, 20, official="U1", category="aut", described=True, file=True),
        "k2": ins(video_id, 40, official="CC", category="kroki", described=True, description="Drugi raz kroki", file=True),
        "t2": ins(video_id, 45, whole_team=True, category="własna", custom="Kontakt z ławką", described=True, file=True),
        "a2": ins(video_id, 48, official="U2", category="aut", file=True),
    }
    return match_id, video_id, ids


def test_previous_and_next_follow_the_filters_the_user_came_from(vue_ui):
    vue_ui.allow("Failed to load resource")  # the placeholder clip files are not playable
    match_id, _, ids = six_clips(vue_ui)
    page = vue_ui.page("admin")
    page.goto(f"/clips?match_id={match_id}&described=1")
    items = page.locator(".clip-result")
    expect(items).to_have_count(4)
    items.nth(1).get_by_role("link").click()
    expect(page).to_have_url(re.compile(rf"/clips/{ids['a1']}\?.*described=1"))
    expect(page.get_by_role("heading", level=1)).to_contain_text("0:20")
    previous = page.get_by_role("link", name=re.compile("Poprzedni klip"))
    following = page.get_by_role("link", name=re.compile("Następny klip"))
    expect(previous).to_have_text(re.compile(r"\(0:10\)"))  # skips the undescribed 0:15
    expect(following).to_have_text(re.compile(r"\(0:40\)"))

    following.click()
    expect(page).to_have_url(re.compile(rf"/clips/{ids['k2']}\?.*described=1"))
    facts = page.locator(".clip-facts")
    expect(page.locator(".clip-description")).to_have_text("Drugi raz kroki")
    expect(facts).to_contain_text("Q2 · 0:05 od początku kwarty (czas nagrania)")
    expect(facts).to_contain_text("CC · Roman Sędzia")
    page.get_by_role("link", name=re.compile("Następny klip")).click()
    expect(page.get_by_role("heading", level=1)).to_contain_text("0:45")
    expect(page.get_by_role("link", name=re.compile("Następny klip"))).to_have_count(0)
    page.get_by_role("link", name=re.compile("Poprzedni klip")).click()
    page.get_by_role("link", name=re.compile("Poprzedni klip")).click()
    expect(page.get_by_role("heading", level=1)).to_contain_text("0:20")

    page.goto(f"/clips/{ids['n1']}")  # without filters every clip of the match is a neighbour
    expect(page.get_by_role("link", name=re.compile("Poprzedni klip"))).to_have_text(re.compile(r"\(0:10\)"))
    expect(page.get_by_role("link", name=re.compile("Następny klip"))).to_have_text(re.compile(r"\(0:20\)"))


def test_the_clip_page_shows_the_full_description_and_links_to_the_recording(vue_ui):
    vue_ui.allow("Failed to load resource")
    _, video_id, ids = six_clips(vue_ui)
    page = vue_ui.page("admin")
    page.goto(f"/clips/{ids['t2']}")
    facts = page.locator(".clip-facts")
    expect(facts).to_contain_text("Q2 · 0:10 od początku kwarty (czas nagrania)")
    expect(facts).to_contain_text("Kontakt z ławką")
    expect(page.get_by_role("heading", name="Oceny szkoleniowców")).to_be_visible()
    expect(page.get_by_text("Brak ocen.")).to_be_visible()
    page.get_by_role("link", name="Pokaż w pełnym nagraniu").click()
    expect(page).to_have_url(re.compile(rf"/recordings/{video_id}\?t=45$"))


def test_a_description_with_a_custom_category_is_saved(vue_ui):
    page, *_ = cut_clip(vue_ui, 30.0)
    wait_clip_ready(page)
    expect(page.get_by_text("Znacznik do opisania.")).to_be_visible()
    page.get_by_role("button", name="Edytuj opis").click()
    custom = page.get_by_label("Nazwa własnej kategorii")
    expect(custom).to_have_count(0)
    page.get_by_label("Kategoria", exact=True).click()
    page.get_by_role("option", name="własna", exact=True).click()
    expect(custom).to_be_visible()
    page.get_by_label("Kategoria", exact=True).click()
    page.get_by_role("option", name="kroki", exact=True).click()
    expect(custom).to_have_count(0)

    page.get_by_label("Kategoria", exact=True).click()
    page.get_by_role("option", name="własna", exact=True).click()
    custom.fill("ustawienie przy autach")
    page.get_by_label("Sędzia", exact=True).click()
    page.get_by_role("option", name="CC · Roman Sędzia", exact=True).click()
    page.get_by_label("Opis", exact=True).fill("Sytuacja przy linii bocznej")
    page.get_by_role("button", name="Zapisz opis").click()
    expect(page.get_by_role("button", name="Zapisz opis")).to_have_count(0)
    facts = page.locator(".clip-facts")
    expect(facts).to_contain_text("ustawienie przy autach")
    expect(facts).to_contain_text("CC · Roman Sędzia")
    expect(page.locator(".clip-description")).to_have_text("Sytuacja przy linii bocznej")
    expect(page.get_by_text("Znacznik do opisania.")).to_have_count(0)

    page.get_by_role("button", name="Edytuj opis").click()
    expect(page.get_by_label("Nazwa własnej kategorii")).to_have_value("ustawienie przy autach")


def test_a_cut_error_offers_a_recut_that_the_worker_performs_and_a_clip_outside_the_recording_only_a_delete(vue_ui, vue_server):
    match_id = vue_server.make_match()
    video_id = vue_server.make_ready_video(match_id, content="Q1,Q2")
    vue_server.set_mark(video_id, "Q1", 5.0)
    vue_server.set_mark(video_id, "Q2", 35.0)
    failed = vue_server.insert_clip(video_id, 20.0, status="error", error="ffmpeg: nieoczekiwany błąd")
    outside = vue_server.insert_clip(video_id, 30.0, status="error", error="Moment poza nagraniem: 99:00 (nagranie trwa 0:50)")
    page = vue_ui.page("admin")

    page.goto(f"/clips/{outside}")
    expect(page.get_by_role("alert")).to_contain_text("Moment poza nagraniem")
    expect(page.get_by_role("button", name="Wytnij ponownie")).to_have_count(0)
    page.get_by_role("button", name="Usuń klip").click()
    page.get_by_role("dialog").get_by_role("button", name="Usuń klip").click()
    expect(page).to_have_url(re.compile(rf"/matches/{match_id}$"))
    assert vue_server.clip(outside) is None

    page.goto(f"/clips/{failed}")
    expect(page.get_by_role("alert")).to_contain_text("Nie udało się wyciąć klipu: ffmpeg: nieoczekiwany błąd")
    page.get_by_role("button", name="Wytnij ponownie").click()
    wait_clip_ready(page)  # the worker really cuts
    assert vue_server.clip(failed).status == "cut"
    expect(page.get_by_role("alert")).to_have_count(0)
    assert download_name(page) == "II-liga.mp4"


def test_the_download_file_name_follows_the_description_and_the_category(vue_ui):
    page, *_ = cut_clip(vue_ui, 40.0)
    wait_clip_ready(page)
    edit_description(page, official="CC · Roman Sędzia", category="blok / szarża")
    expect(page.locator(".clip-facts")).to_contain_text("blok / szarża")
    expect(page.get_by_text("Znacznik do opisania.")).to_have_count(0)
    assert download_name(page) == "II-liga_Sedzia_blok-szarza.mp4"

    edit_description(page, official="Cały zespół", category="własna", custom="Zażółć gęślą jaźń")
    expect(page.locator(".clip-facts")).to_contain_text("Zażółć gęślą jaźń")
    assert download_name(page) == "II-liga_zespol_Zazolc-gesla-jazn.mp4"


@pytest.mark.xfail(strict=True, reason="MatchClips.vue links to the clip without the match-tab filters, so previous/next ignore them")
def test_a_clip_opened_from_the_match_tab_keeps_the_filters_for_previous_and_next(vue_ui):
    vue_ui.allow("Failed to load resource")
    match_id, _, ids = six_clips(vue_ui)
    page = vue_ui.page("admin")
    page.goto(f"/matches/{match_id}")
    page.get_by_label("Opis klipu", exact=True).click()
    page.get_by_role("option", name="Opisane", exact=True).click()
    expect(page.locator("#klipy .q-item")).to_have_count(4)
    page.locator("#klipy .q-item").nth(1).get_by_role("link").click()
    expect(page).to_have_url(re.compile(rf"/clips/{ids['a1']}\?.*described=1"))
    expect(page.get_by_role("link", name=re.compile("Poprzedni klip"))).to_have_text(re.compile(r"\(0:10\)"))
    expect(page.get_by_role("link", name=re.compile("Następny klip"))).to_have_text(re.compile(r"\(0:40\)"))
