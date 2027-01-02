"""Retention on the Vue host: the expiry note, the retention setting and removing a full recording early while its
clips keep playing (ported from test_admin_panel.py).
"""
import re
import shutil
from datetime import timedelta

from playwright.sync_api import expect
from tests.e2e.test_vue_player import play

from app.models import Video
from app.timeutil import utcnow


def test_the_match_page_says_how_long_the_full_recording_stays(vue_ui, vue_server):
    match_id = vue_server.make_match()
    video_id = vue_server.make_ready_video(match_id)
    with vue_server.db() as db:
        db.get(Video, video_id).expires_at = utcnow() + timedelta(days=2, hours=3)
        db.commit()
    page = vue_ui.page("coach")
    page.goto(f"/matches/{match_id}")
    expect(page.get_by_text("pełne nagranie dostępne jeszcze 3 dni", exact=True)).to_be_visible()
    expect(page.locator(".recording-expiry")).to_contain_text("Pełne nagranie dostępne jeszcze 3 dni")  # per recording too

    with vue_server.db() as db:
        db.get(Video, video_id).expires_at = utcnow() + timedelta(days=200)
        db.commit()
    page.reload()
    expect(page.get_by_role("heading", name="Nagrania")).to_be_visible()
    expect(page.get_by_text("pełne nagranie dostępne jeszcze")).to_have_count(0)  # far from the deadline: no note


def test_admin_changes_retention_days_with_validation_and_the_recalculate_option(vue_ui, vue_server):
    vue_ui.allow("status of 422")
    match_id = vue_server.make_match()
    video_id = vue_server.make_ready_video(match_id)
    with vue_server.db() as db:
        video = db.get(Video, video_id)
        video.expires_at = video.created_at + timedelta(days=30)
        db.commit()
        before = video.expires_at

    admin = vue_ui.page("admin")
    admin.goto("/admin/retention")
    days = admin.get_by_label("Liczba dni od przesłania")
    days.evaluate("el => { el.removeAttribute('min'); el.removeAttribute('max'); el.removeAttribute('required'); }")
    days.fill("0")  # the browser's own range check is out of the way: the server must refuse it
    admin.get_by_role("button", name="Zapisz", exact=True).click()
    expect(admin.get_by_role("alert").filter(has_text="Liczba dni retencji")).to_contain_text("w zakresie 1–365")
    expect(days).to_have_value("0")

    days.fill("14")
    admin.get_by_role("button", name="Zapisz", exact=True).click()
    expect(admin.get_by_role("status").filter(has_text="14 dni")).to_be_visible()
    expect(days).to_have_value("14")
    with vue_server.db() as db:
        assert db.get(Video, video_id).expires_at == before  # existing recordings keep their deadline

    admin.get_by_label("Przelicz termin dla istniejących nagrań").check()
    admin.get_by_role("button", name="Zapisz", exact=True).click()
    admin.get_by_role("dialog").get_by_role("button", name="Anuluj").click()
    with vue_server.db() as db:
        assert db.get(Video, video_id).expires_at == before
    admin.get_by_role("button", name="Zapisz", exact=True).click()
    admin.get_by_role("dialog").get_by_role("button", name="Przelicz").click()
    expect(admin.get_by_role("status").filter(has_text="Przeliczono termin")).to_be_visible()
    with vue_server.db() as db:
        video = db.get(Video, video_id)
        assert video.expires_at == video.created_at + timedelta(days=14)


def test_admin_removes_the_full_recording_early_while_the_clips_still_play(vue_ui, vue_server):
    match_id = vue_server.make_match(team_a="Zniknie", team_b="Nagranie")
    video_id = vue_server.make_ready_video(match_id, content="Q1")
    vue_server.set_mark(video_id, "Q1", 0.0)
    with vue_server.db() as db:  # the list is paged by deadline: an early one keeps this recording on the first page
        db.get(Video, video_id).expires_at = utcnow() + timedelta(hours=1)
        db.commit()
    clip_id = vue_server.insert_clip(video_id, 25.0, official="CC", category="kroki", described=True, file=True)
    shutil.copy(vue_server.sample, vue_server.data_dir / vue_server.clip(clip_id).clip_path)
    page = vue_ui.page("admin")
    page.goto("/admin/retention")
    expect(page.get_by_role("heading", name="Zajętość dysku")).to_be_visible()
    for label in ("Pełne nagrania", "Klipy", "Wolne miejsce", "Zarezerwowane"):
        expect(page.get_by_role("listitem").filter(has_text=label).first).to_be_visible()
    row = page.get_by_role("listitem").filter(has_text="Zniknie – Nagranie")
    expect(row).to_have_count(1)
    expect(row).to_contain_text("1 klip")
    page.goto(f"/clips/{clip_id}")
    page.wait_for_function("() => document.querySelector('video')?.readyState >= 1")
    expect(page.get_by_role("link", name="Pokaż w pełnym nagraniu")).to_be_visible()

    page.goto("/admin/retention")
    row = page.get_by_role("listitem").filter(has_text="Zniknie – Nagranie")
    row.get_by_role("button", name="Usuń pełne nagranie").click()
    page.get_by_role("dialog").get_by_role("button", name="Anuluj").click()
    expect(row).to_have_count(1)
    row.get_by_role("button", name="Usuń pełne nagranie").click()
    page.get_by_role("dialog").get_by_role("button", name="Usuń nagranie").click()
    expect(page.get_by_role("status").filter(has_text="Usunięto pełne nagranie")).to_be_visible()
    expect(row).to_have_count(0)  # a purged recording leaves the list

    viewer = vue_ui.page("admin")
    viewer.goto(f"/matches/{match_id}")
    expect(viewer.get_by_text("Pełne nagranie zostało usunięte")).to_be_visible()
    expect(viewer.get_by_role("link", name="Otwórz analizę")).to_have_count(0)
    viewer.goto(f"/recordings/{video_id}")
    expect(viewer.get_by_text("Pełne nagranie jest obecnie niedostępne.")).to_be_visible()
    expect(viewer.locator("video")).to_have_count(0)
    expect(viewer.get_by_role("button", name=re.compile("Wytnij −"))).to_have_count(0)
    for key in ("z", "m", "q", "Backspace", "?"):
        viewer.keyboard.press(key)
    viewer.wait_for_timeout(500)
    assert len(vue_server.clips_of(video_id)) == 1
    assert vue_server.marks_of(video_id) == {"Q1": 0.0}

    clip_page = vue_ui.page("admin")
    clip_page.goto(f"/clips/{clip_id}")
    clip_page.wait_for_function("() => document.querySelector('video')?.readyState >= 1 && document.querySelector('video').duration > 0")
    play(clip_page, "document.querySelector('video')")
    clip_page.wait_for_function("() => document.querySelector('video')?.currentTime > 0.5")
    expect(clip_page.get_by_role("link", name="Pokaż w pełnym nagraniu")).to_have_count(0)
