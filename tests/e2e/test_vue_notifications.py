"""The bell, the notification list and the jump from a notification to the clip on the Vue host."""
import re

import pytest
from playwright.sync_api import expect

from app import notify


def mark_everything_read(server, key: str) -> None:
    """The server is shared: start from a clean bell."""
    with server.db() as db:
        notify.mark_all_read(db, server.users[key])
        db.commit()


@pytest.fixture()
def clip(vue_server):
    match_id = vue_server.make_match()
    video_id = vue_server.make_ready_video(match_id, content="full")
    vue_server.set_mark(video_id, "Q1", 0.0)
    clip_id = vue_server.insert_clip(video_id, 18.0, official="CC", category="kroki", described=True)
    mark_everything_read(vue_server, "referee")
    return clip_id


def test_rating_reaches_the_crew_referee_who_clicks_through(vue_ui, vue_server, clip):
    referee = vue_ui.page("referee")
    referee.goto("/matches")
    bell = referee.get_by_role("link", name="Powiadomienia")
    expect(bell).to_be_visible()
    expect(bell.locator(".q-badge")).to_have_count(0)

    coach = vue_ui.page("coach")
    coach.goto(f"/clips/{clip}")
    coach.get_by_label("Ocena", exact=True).click()
    coach.get_by_role("option", name="nieprawidłowa", exact=True).click()
    coach.get_by_label("Uzasadnienie oceny").fill("Za późna reakcja")
    coach.get_by_role("button", name="Zapisz ocenę").click()
    expect(coach.locator("#oceny")).to_contain_text("Za późna reakcja")

    referee.get_by_role("link", name="Klipy", exact=True).first.click()  # any navigation refreshes the bell
    unread = referee.get_by_role("link", name="Powiadomienia, nieprzeczytane: 1")
    expect(unread).to_be_visible()
    expect(unread.locator(".q-badge")).to_have_text("1")

    unread.click()
    expect(referee).to_have_url(re.compile(r"/notifications$"))
    item = referee.locator(".q-item.row-highlighted")
    expect(item).to_have_count(1)
    expect(item).to_contain_text("Cezary Trener")
    expect(item).to_contain_text("nowa ocena klipu")
    expect(item).to_contain_text("Q1 0:18")
    expect(item).to_contain_text("nieprawidłowa")

    item.get_by_role("button", name="Otwórz").click()
    expect(referee).to_have_url(re.compile(rf"/clips/{clip}#oceny$"))
    expect(referee.locator("#oceny")).to_contain_text("Za późna reakcja")
    assert referee.evaluate("document.getElementById('oceny').getBoundingClientRect().top < window.innerHeight")
    expect(referee.get_by_role("link", name="Powiadomienia", exact=True)).to_be_visible()  # the bell is clear again

    referee.goto("/notifications")
    expect(referee.get_by_text("Brak powiadomień.")).to_have_count(0)
    expect(referee.locator(".q-item.row-highlighted")).to_have_count(0)


def test_a_comment_notification_opens_the_clip_at_the_comments(vue_ui, vue_server, clip):
    vue_server.add_comment(clip, "coach", "Dobra pozycja")
    referee = vue_ui.page("referee")
    referee.goto("/notifications")
    item = referee.locator(".q-item.row-highlighted")
    expect(item).to_have_count(1)
    expect(item).to_contain_text("komentarz do klipu")
    item.get_by_role("button", name="Otwórz").click()
    expect(referee).to_have_url(re.compile(rf"/clips/{clip}#komentarze$"))
    expect(referee.locator("#komentarze")).to_contain_text("Dobra pozycja")
    referee.go_back()
    expect(referee).to_have_url(re.compile(r"/notifications$"))
    expect(referee.locator(".q-item.row-highlighted")).to_have_count(0)  # opening marked it as read


def test_a_match_comment_notification_opens_the_match_at_the_comments(vue_ui, vue_server):
    from app import feedback
    match_id = vue_server.make_match(team_a="Komentarz", team_b="Meczowy")
    mark_everything_read(vue_server, "referee")
    with vue_server.db() as db:
        feedback.create_comment(db, vue_server.users["coach"], "Uwaga do całego meczu", match_id=match_id)
        db.commit()
    referee = vue_ui.page("referee")
    referee.goto("/notifications")
    item = referee.locator(".q-item.row-highlighted")
    expect(item).to_contain_text("komentarz do meczu")
    item.get_by_role("button", name="Otwórz").click()
    expect(referee).to_have_url(re.compile(rf"/matches/{match_id}#komentarze$"))
    expect(referee.locator("#komentarze")).to_contain_text("Uwaga do całego meczu")


def test_marking_one_and_all_as_read(vue_ui, vue_server, clip):
    vue_server.add_comment(clip, "coach", "Pierwszy")
    vue_server.add_comment(clip, "coach", "Drugi")
    referee = vue_ui.page("referee")
    referee.goto("/notifications")
    items = referee.locator(".q-item.row-highlighted")
    expect(items).to_have_count(2)
    expect(referee.get_by_role("link", name="Powiadomienia, nieprzeczytane: 2")).to_be_visible()
    items.first.get_by_role("button", name="Oznacz jako przeczytane").click()
    expect(items).to_have_count(1)
    referee.get_by_role("button", name="Oznacz wszystkie jako przeczytane").click()
    expect(items).to_have_count(0)
    expect(referee.get_by_role("button", name="Oznacz wszystkie jako przeczytane")).to_have_count(0)
    referee.reload()
    expect(referee.get_by_role("link", name="Powiadomienia", exact=True)).to_be_visible()


@pytest.mark.parametrize("leave", ["back", "reload"])
def test_two_comment_notifications_on_one_clip_are_read_when_the_list_is_seen_again(vue_ui, vue_server, clip, leave):
    vue_server.add_comment(clip, "coach", "Pierwszy")
    vue_server.add_comment(clip, "coach", "Drugi")
    referee = vue_ui.page("referee")
    referee.goto("/notifications")
    items = referee.locator(".q-item.row-highlighted")
    expect(items).to_have_count(2)
    expect(referee.get_by_role("link", name="Powiadomienia, nieprzeczytane: 2")).to_be_visible()

    items.first.get_by_role("button", name="Otwórz").click()
    expect(referee).to_have_url(re.compile(rf"/clips/{clip}#komentarze$"))
    if leave == "back":
        referee.go_back()
    else:
        referee.goto("/notifications")
    expect(referee).to_have_url(re.compile(r"/notifications$"))
    expect(items).to_have_count(0)  # both are about the clip that was opened
    expect(referee.get_by_role("link", name="Powiadomienia", exact=True)).to_be_visible()


@pytest.mark.xfail(strict=True, reason="AppHeader refreshes the bell only after a navigation and every 60 s, not when the "
                                       "tab comes back to the front")
def test_the_bell_refreshes_when_the_tab_comes_back_to_the_front(vue_ui, vue_server, clip):
    referee = vue_ui.page("referee")
    referee.goto("/matches")
    expect(referee.get_by_role("link", name="Powiadomienia", exact=True)).to_be_visible()
    vue_server.add_comment(clip, "coach", "Nowy komentarz")
    referee.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    expect(referee.get_by_role("link", name="Powiadomienia, nieprzeczytane: 1")).to_be_visible()


@pytest.mark.xfail(strict=True, reason="AppHeader does not refresh the bell on pageshow, so a page restored from the "
                                       "back-forward cache keeps a stale count")
def test_the_bell_refreshes_when_the_page_is_restored_from_the_back_forward_cache(vue_ui, vue_server, clip):
    vue_server.add_comment(clip, "coach", "Komentarz")
    referee = vue_ui.page("referee")
    referee.goto("/matches")
    expect(referee.get_by_role("link", name="Powiadomienia, nieprzeczytane: 1")).to_be_visible()
    mark_everything_read(vue_server, "referee")
    referee.evaluate("window.dispatchEvent(new PageTransitionEvent('pageshow', {persisted: true}))")
    expect(referee.get_by_role("link", name="Powiadomienia", exact=True)).to_be_visible()
