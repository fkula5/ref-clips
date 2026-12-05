"""The match screen on the Vue host: recordings (conversion progress, missing quarter marks, expiry, download),
crew markers, the undescribed counter and the clip list (filters, a selection that survives pages and filters)."""
import re
from datetime import timedelta

from playwright.sync_api import expect
from sqlalchemy import select

from app.models import Job, ShareLinkClip, Video
from app.timeutil import utcnow


def test_recordings_show_progress_missing_quarters_expiry_and_download(vue_ui, vue_server):
    match_id = vue_server.make_match(level="I liga")
    ready_id = vue_server.make_ready_video(match_id, label="Gotowe")
    converting_id = vue_server.make_ready_video(match_id, label="W konwersji")
    with vue_server.db() as db:
        db.get(Video, ready_id).expires_at = utcnow() + timedelta(days=3)
        converting = db.get(Video, converting_id)
        converting.status, converting.proxy_path = "processing", None
        db.add(Job(type="transcode", status="running", progress=0.42, video_id=converting_id))
        db.commit()

    page = vue_ui.page("referee")  # the crew: has an account, is marked as "to Ty" and may download
    page.goto(f"/matches/{match_id}")
    expect(page.get_by_text("Konwersja: 42%")).to_be_visible()
    expect(page.get_by_role("progressbar", name="Postęp konwersji")).to_be_visible()
    expect(page.get_by_text("Po konwersji oryginał jest usuwany")).to_be_visible()
    expect(page.get_by_text(re.compile(r"Pełne nagranie dostępne jeszcze 3 dni \(do \d\d\.\d\d\.\d{4}\)\."))).to_be_visible()
    expect(page.get_by_text("Ustaw początki kwart, żeby klipy miały kwartę i czas.")).to_be_visible()
    banner = page.get_by_role("status").filter(has_text="Ustaw początki kwart")
    link = banner.get_by_role("link", name="Gotowe")
    expect(link).to_have_attribute("href", f"/recordings/{ready_id}#poczatki-kwart")
    expect(banner).to_contain_text("brakuje: Q1, Q2, Q3, Q4")
    expect(banner.get_by_role("link", name="W konwersji")).to_have_count(0)  # nothing to mark until it is converted
    download = page.get_by_role("link", name=re.compile("Pobierz nagranie"))
    expect(download).to_have_attribute("href", f"/videos/{ready_id}/download")
    expect(page.get_by_text("Pobierany plik to wersja robocza 720p, nie oryginał.")).to_be_visible()
    expect(page.locator(".crew-chip", has_text="to Ty")).to_have_count(1)
    expect(page.locator(".crew-chip", has_text="bez konta")).to_have_count(1)
    expect(page.locator(".crew-chip", has_text="Kasia Żółć")).to_contain_text("bez konta")
    expect(page.get_by_text("Dodał(a):")).to_be_visible()
    expect(page.locator(".team-colors")).to_contain_text("Legia (białe)")

    link.click()
    expect(page).to_have_url(re.compile(rf"/recordings/{ready_id}#poczatki-kwart$"))

    outsider = vue_ui.page("outsider")
    outsider.goto(f"/matches/{match_id}")
    expect(outsider.get_by_role("heading", name="Nagrania")).to_be_visible()
    expect(outsider.get_by_role("link", name=re.compile("Pobierz nagranie"))).to_have_count(0)

    for period, at in (("Q1", 0.0), ("Q2", 10.0), ("Q3", 20.0), ("Q4", 30.0)):
        vue_server.set_mark(ready_id, period, at)
    page.goto(f"/matches/{match_id}")
    expect(page.get_by_text("Konwersja: 42%")).to_be_visible()
    expect(page.get_by_text("Ustaw początki kwart")).to_have_count(0)


def test_undescribed_counter_and_filters_on_the_match_page(vue_ui, vue_server):
    match_id = vue_server.make_match()
    video_id = vue_server.make_ready_video(match_id)
    for period, at in (("Q1", 0.0), ("Q2", 20.0)):
        vue_server.set_mark(video_id, period, at)
    vue_server.insert_clip(video_id, 5.0, official="CC", category="aut", described=True, file=True, description="Opisany w Q1")
    vue_server.insert_clip(video_id, 25.0, official="U1", category="aut", described=True, file=True, description="Opisany w Q2")
    vue_server.insert_clip(video_id, 30.0, file=True)

    page = vue_ui.page("coach")
    page.goto(f"/matches/{match_id}")
    expect(page.get_by_role("heading", name="Klipy (3, nieopisane: 1)")).to_be_visible()
    expect(page.get_by_role("link", name="Opisz znaczniki (1)")).to_be_visible()
    page.get_by_label("Opis klipu", exact=True).click()
    page.get_by_role("option", name="Nieopisane", exact=True).click()
    expect(page).to_have_url(re.compile(r"described=0"))
    expect(page.locator("#klipy .q-item")).to_have_count(1)
    expect(page.get_by_text("Pokazano 1 z 3.")).to_be_visible()
    expect(page.get_by_role("heading", name="Klipy (3, nieopisane: 1)")).to_be_visible()

    page.get_by_label("Opis klipu", exact=True).click()
    page.get_by_role("option", name="Opisane", exact=True).click()
    page.get_by_label("Kwarta", exact=True).click()
    page.get_by_role("option", name="Q2", exact=True).click()
    expect(page.locator("#klipy .q-item")).to_have_count(1)
    expect(page.locator("#klipy")).to_contain_text("Opisany w Q2")
    page.get_by_label("Sędzia", exact=True).click()
    page.get_by_role("option", name=re.compile("CC")).click()
    expect(page.get_by_text("Brak klipów dla wybranych filtrów.")).to_be_visible()


def test_selection_survives_pages_and_filters_and_shares_clips_from_two_pages(vue_ui, vue_server):
    match_id = vue_server.make_match(team_a="Paginacja", team_b="Klipów")
    video_id = vue_server.make_ready_video(match_id)
    ids = [vue_server.insert_clip(video_id, float(t), official="CC", category="aut", described=True, file=True)
           for t in range(1, 56)]
    page = vue_ui.page("admin")
    page.goto(f"/clips?match_id={match_id}&category_id={vue_server.category_id('aut')}")
    items = page.locator(".clip-result")
    expect(items).to_have_count(50)
    page.evaluate("window.__bez_przeladowania = true")

    items.first.get_by_role("checkbox").check()
    expect(page.get_by_text("Zaznaczone: 1")).to_be_visible()
    page.get_by_role("button", name="2", exact=True).click()
    expect(page).to_have_url(re.compile(r"page=2"))
    expect(items).to_have_count(5)
    expect(page.get_by_text("Zaznaczone: 1")).to_be_visible()
    items.last.get_by_role("checkbox").check()
    expect(page.get_by_text("Zaznaczone: 2")).to_be_visible()

    page.reload()  # the selection is kept for the tab
    expect(items).to_have_count(5)
    expect(page.get_by_text("Zaznaczone: 2")).to_be_visible()
    page.get_by_label("Kategoria").click()
    page.get_by_role("option", name="aut", exact=True).click()
    page.get_by_role("button", name="Filtruj").click()
    expect(page.get_by_text("Zaznaczone: 2")).to_be_visible()  # a filter change does not clear it either

    page.get_by_role("button", name="Udostępnij wybrane").click()
    expect(page.get_by_label("Skopiuj link")).to_have_value(re.compile(r"/s/"))
    expect(page.get_by_text("Zaznaczone:")).to_have_count(0)  # cleared after a successful share
    with vue_server.db() as db:
        shared = set(db.scalars(select(ShareLinkClip.clip_id).where(ShareLinkClip.clip_id.in_(ids))))
    assert shared == {ids[0], ids[-1]}

    items.first.get_by_role("checkbox").check()
    expect(page.get_by_text("Zaznaczone: 1")).to_be_visible()
    page.get_by_role("button", name="Wyczyść zaznaczenie").click()
    expect(page.get_by_text("Zaznaczone:")).to_have_count(0)


def test_the_match_page_shares_selected_clips_across_pages(vue_ui, vue_server):
    match_id = vue_server.make_match(team_a="Mecz", team_b="Udostępnienia")
    video_id = vue_server.make_ready_video(match_id)
    ids = [vue_server.insert_clip(video_id, float(t), official="CC", category="aut", described=True, file=True)
           for t in range(1, 56)]
    page = vue_ui.page("coach")
    page.goto(f"/matches/{match_id}")
    boxes = page.locator("#klipy").get_by_role("checkbox")
    expect(boxes).to_have_count(50)
    boxes.first.check()
    expect(page.get_by_text("Zaznaczone: 1")).to_be_visible()
    page.locator("#klipy").get_by_role("button", name="2", exact=True).click()
    expect(boxes).to_have_count(5)
    expect(page.get_by_text("Zaznaczone: 1")).to_be_visible()
    boxes.last.check()
    expect(page.get_by_text("Zaznaczone: 2")).to_be_visible()
    page.get_by_role("button", name="Udostępnij wybrane").click()
    expect(page.get_by_label("Skopiuj link")).to_have_value(re.compile(r"/s/"))
    with vue_server.db() as db:
        shared = set(db.scalars(select(ShareLinkClip.clip_id).where(ShareLinkClip.clip_id.in_(ids))))
    assert shared == {ids[0], ids[-1]}
