"""Navigation on the Vue host: scroll restoration, anchors, expired sessions, focus, and the small player and
group fixes that came with them (arrow keys on the clip page, full window, referee links).
"""
import re
from datetime import date
from types import SimpleNamespace

import pytest
from playwright.sync_api import expect

from app import groups
from app.models import GroupMember, User
from tests.e2e.support import PASSWORD, USERS


@pytest.fixture(scope="module")
def world(vue_server):
    match_id = vue_server.make_match(level="II liga", day=date(2026, 10, 28))
    video_id = vue_server.make_ready_video(match_id)
    for period, at in (("Q1", 5.0), ("Q2", 15.0), ("Q3", 25.0), ("Q4", 35.0)):
        vue_server.set_mark(video_id, period, at)
    clip_ids = [vue_server.insert_clip(video_id, 5.0 + 3 * n, official="CC", category="kroki", described=True,
                                       file=True, description=f"Klip nawigacji {n}") for n in range(12)]
    vue_server.add_comment(clip_ids[0], "coach", "Komentarz do przewinięcia")
    own_id = vue_server.add_standalone_clip(description="Klip z odtwarzaczem")
    with vue_server.db() as db:
        coach = db.get(User, vue_server.users["coach"])
        group = groups.create_group(db, coach, "Grupa nawigacji", "")
        group.members.append(GroupMember(user_id=vue_server.users["second"], role="referee"))
        db.commit()
        group_id = group.id
    return SimpleNamespace(match_id=match_id, video_id=video_id, clip_ids=clip_ids, own_id=own_id, group_id=group_id)


def in_viewport(page, selector: str) -> bool:
    return page.evaluate("""selector => {
      const box = document.querySelector(selector)?.getBoundingClientRect()
      return Boolean(box) && box.top < window.innerHeight && box.bottom > 0
    }""", selector)


def test_back_restores_the_scroll_position_of_the_list(vue_ui, world):
    page = vue_ui.page("admin", viewport={"width": 1280, "height": 500})
    page.goto(f"/matches/{world.match_id}")
    clips = page.locator("#klipy a[href^='/clips/']")
    expect(clips.first).to_be_visible()
    page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
    link = clips.last
    link.scroll_into_view_if_needed()
    before = page.evaluate("window.scrollY")
    assert before > 200
    link.click()
    expect(page).to_have_url(re.compile(r"/clips/\d+$"))
    expect(page.get_by_role("heading", level=1)).to_be_visible()
    assert page.evaluate("window.scrollY") < 50  # a new page starts at the top
    page.go_back()
    expect(page.locator("#klipy")).to_be_visible()
    page.wait_for_function(f"() => Math.abs(window.scrollY - {before}) < 5")


@pytest.mark.parametrize("path, anchor", [
    ("/matches/{match}#komentarze", "#komentarze"),
    ("/matches/{match}#klipy", "#klipy"),
    ("/clips/{clip}#komentarze", "#komentarze"),
    ("/recordings/{video}#poczatki-kwart", "#poczatki-kwart"),
])
def test_an_anchor_in_the_address_scrolls_once_the_page_has_loaded(vue_ui, world, path, anchor):
    page = vue_ui.page("admin", viewport={"width": 1280, "height": 500})
    page.goto(path.format(match=world.match_id, clip=world.clip_ids[0], video=world.video_id))
    expect(page.locator(anchor)).to_be_visible()
    page.wait_for_function("() => selector => { const b = document.querySelector(selector).getBoundingClientRect(); return b.top >= 0 && b.top < innerHeight }", arg=anchor)
    assert page.evaluate("window.scrollY") > 0


def test_the_sheet_anchor_of_a_match_scrolls(vue_ui, world):
    page = vue_ui.page("coach", viewport={"width": 1280, "height": 500})
    page.goto(f"/matches/{world.match_id}#arkusz")
    page.wait_for_function("() => document.getElementById('arkusz') && document.getElementById('arkusz').getBoundingClientRect().top < innerHeight")


def test_an_expired_session_goes_to_the_login_page_and_back(vue_ui, world):
    vue_ui.allow("status of 401")
    page = vue_ui.page("admin")
    clip_id = world.clip_ids[1]
    page.goto(f"/clips/{clip_id}")
    expect(page.get_by_role("heading", level=1)).to_contain_text("Klip")
    page.context.clear_cookies()
    page.get_by_role("button", name="Odśwież klip").click()
    expect(page).to_have_url(re.compile(r"/auth/login\?next="))
    expect(page.get_by_role("heading", name="Zaloguj się")).to_be_visible()
    page.get_by_label("Adres e-mail").fill(USERS["admin"][0])
    page.get_by_label("Hasło", exact=True).fill(PASSWORD)
    page.get_by_role("button", name="Zaloguj się").click()
    expect(page).to_have_url(re.compile(rf"/clips/{clip_id}$"))
    expect(page.get_by_role("heading", level=1)).to_contain_text("Klip")


def test_the_page_heading_takes_focus_and_a_skip_link_is_first(vue_ui, world):
    page = vue_ui.page("admin")
    page.goto("/matches")
    expect(page.get_by_role("heading", level=1, name="Mecze")).to_be_visible()
    page.keyboard.press("Tab")
    skip = page.get_by_role("link", name="Przejdź do treści")
    expect(skip).to_be_focused()
    expect(skip).to_be_visible()
    page.keyboard.press("Enter")
    expect(page.locator("#main-content")).to_be_focused()
    page.goto(f"/matches/{world.match_id}")
    page.get_by_role("link", name="Klipy").first.click()
    expect(page).to_have_url(re.compile(r"/clips$"))
    expect(page.locator("main h1")).to_be_focused()


def test_referees_in_a_group_link_to_their_profile(vue_ui, world):
    page = vue_ui.page("coach")
    page.goto(f"/groups/{world.group_id}")
    page.get_by_role("link", name="Ula Druga").click()
    expect(page).to_have_url(re.compile(r"/referees/\d+$"))
    expect(page.get_by_role("heading", level=1)).to_contain_text("Ula Druga")


def test_arrow_keys_on_the_clip_page_seek_by_1_and_5_seconds(vue_ui, world):
    page = vue_ui.page("admin")
    page.goto(f"/clips/{world.own_id}")
    video = page.locator("video")
    page.wait_for_function("() => document.querySelector('video')?.readyState >= 1")
    page.evaluate("const v = document.querySelector('video'); v.pause(); v.currentTime = 10")
    page.wait_for_function("() => Math.abs(document.querySelector('video').currentTime - 10) < 0.2")
    expect(video).to_be_visible()
    page.keyboard.press("ArrowRight")
    page.wait_for_function("() => Math.abs(document.querySelector('video').currentTime - 11) < 0.2")
    page.keyboard.press("Shift+ArrowLeft")
    page.wait_for_function("() => Math.abs(document.querySelector('video').currentTime - 6) < 0.2")
    page.get_by_role("button", name="Edytuj opis").click()
    page.get_by_label("Opis").first.focus()
    page.keyboard.press("ArrowLeft")  # typing in a field must not seek
    assert abs(page.evaluate("document.querySelector('video').currentTime") - 6) < 0.2


def test_the_recording_goes_full_window_where_element_fullscreen_is_missing(vue_ui, world):
    page = vue_ui.page("admin", viewport={"width": 390, "height": 800})
    page.add_init_script("""
      for (const name of ['requestFullscreen', 'webkitRequestFullscreen', 'webkitRequestFullScreen']) delete Element.prototype[name];
    """)
    page.goto(f"/recordings/{world.video_id}")
    studio = page.locator(".recording-studio")
    expect(studio).to_be_visible()
    page.get_by_role("button", name="Pełny ekran analizy (F)").click()
    expect(studio).to_have_class(re.compile("full-window"))
    assert page.evaluate("!document.fullscreenElement")
    box = studio.bounding_box()
    assert box["width"] == 390 and box["height"] >= 799 and box["y"] == 0, box
    assert page.evaluate("document.documentElement.style.overflow") == "hidden"
    page.keyboard.press("Escape")
    expect(studio).not_to_have_class(re.compile("full-window"))
    assert page.evaluate("document.documentElement.style.overflow") == ""
    page.locator(".studio-clock").click()  # shortcuts are ignored while a button has focus
    page.keyboard.press("f")
    expect(studio).to_have_class(re.compile("full-window"))
    page.get_by_role("button", name="Zamknij pełny ekran (F)").click()
    expect(studio).not_to_have_class(re.compile("full-window"))
