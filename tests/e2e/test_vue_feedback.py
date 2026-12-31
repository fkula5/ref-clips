"""Ratings and comments on the Vue host: who may rate, comment, edit and delete (ported from test_feedback.py)."""
import re
import shutil

import pytest
from playwright.sync_api import expect

from app.models import DEFAULT_WORKSPACE_ID, Comment, Rating, Video
from tests.e2e.support import overflow, wait_until


@pytest.fixture()
def clip_world(vue_server):
    match_id = vue_server.make_match()
    video_id = vue_server.make_ready_video(match_id)
    clip_id = vue_server.insert_clip(video_id, 30.0, official="CC", category="kroki", described=True, file=True,
                                     description="Przekroczenie linii")
    shutil.copy(vue_server.sample, vue_server.data_dir / vue_server.clip(clip_id).clip_path)  # a playable clip
    return match_id, clip_id


def choose(page, label: str, option: str) -> None:
    page.get_by_label(label, exact=True).click()
    page.get_by_role("option", name=option, exact=True).click()


def rating_items(page):
    return page.locator("#oceny .q-item")


def comment_items(page):
    return page.locator("#komentarze .q-item")


def test_coach_rates_edits_and_deletes_a_rating_while_others_cannot(vue_ui, clip_world):
    _, clip_id = clip_world
    coach = vue_ui.page("coach")
    coach.goto(f"/clips/{clip_id}")
    expect(coach.locator("#oceny")).to_contain_text("Brak ocen.")
    choose(coach, "Ocena", "nieprawidłowa")
    coach.get_by_label("Uzasadnienie oceny").fill("Gracz nie przekroczył linii.")
    coach.get_by_role("button", name="Zapisz ocenę").click()
    expect(rating_items(coach)).to_have_count(1)
    expect(rating_items(coach)).to_contain_text("nieprawidłowa")
    expect(rating_items(coach)).to_contain_text("Cezary Trener")
    expect(rating_items(coach)).to_contain_text("Gracz nie przekroczył linii.")
    expect(coach.get_by_label("Ocena", exact=True)).to_have_count(0)  # one rating per coach: the form is gone

    coach.get_by_role("button", name="Edytuj ocenę").click()
    choose(coach, "Ocena", "dyskusyjna")
    coach.get_by_role("button", name="Zapisz ocenę").click()
    expect(rating_items(coach)).to_have_count(1)
    expect(rating_items(coach)).to_contain_text("dyskusyjna")
    expect(rating_items(coach)).not_to_contain_text("nieprawidłowa")
    coach.reload()
    expect(rating_items(coach)).to_have_count(1)
    expect(rating_items(coach)).to_contain_text("dyskusyjna")

    referee = vue_ui.page("referee")  # a crew referee reads the rating but has no controls
    referee.goto(f"/clips/{clip_id}")
    expect(rating_items(referee)).to_contain_text("Cezary Trener")
    expect(rating_items(referee)).to_contain_text("dyskusyjna")
    expect(referee.locator("#oceny").get_by_role("button")).to_have_count(0)
    expect(referee.get_by_label("Ocena", exact=True)).to_have_count(0)

    outsider = vue_ui.page("outsider")
    outsider.goto(f"/clips/{clip_id}")
    expect(rating_items(outsider)).to_have_count(1)
    expect(outsider.locator("#oceny").get_by_role("button")).to_have_count(0)

    admin = vue_ui.page("admin")  # an admin corrects and deletes somebody else's rating but cannot add their own
    admin.goto(f"/clips/{clip_id}")
    expect(admin.get_by_label("Ocena", exact=True)).to_have_count(0)
    admin.get_by_role("button", name="Edytuj ocenę").click()
    choose(admin, "Ocena", "prawidłowa")
    admin.get_by_label("Uzasadnienie oceny").fill("Korekta administratora")
    admin.get_by_role("button", name="Zapisz ocenę").click()
    expect(rating_items(admin)).to_contain_text("Cezary Trener")
    expect(rating_items(admin)).to_contain_text("Korekta administratora")
    expect(rating_items(admin)).not_to_contain_text("Adam Admin")
    admin.get_by_role("button", name="Usuń ocenę").click()
    admin.get_by_role("dialog").get_by_role("button", name="Usuń").click()
    expect(admin.locator("#oceny")).to_contain_text("Brak ocen.")
    referee.reload()
    expect(referee.locator("#oceny")).to_contain_text("Brak ocen.")
    expect(referee.get_by_label("Ocena", exact=True)).to_have_count(0)


def test_a_rating_needs_a_verdict_and_too_long_text_keeps_what_was_typed(vue_ui, clip_world):
    vue_ui.allow("status of 422")
    _, clip_id = clip_world
    page = vue_ui.page("coach")
    page.goto(f"/clips/{clip_id}")
    page.get_by_role("button", name="Zapisz ocenę").click()
    expect(page.get_by_text("Wybierz ocenę.")).to_be_visible()
    expect(rating_items(page)).to_have_count(0)

    long_text = "x" * 5001
    choose(page, "Ocena", "prawidłowa")
    page.get_by_label("Uzasadnienie oceny").fill(long_text)
    page.get_by_role("button", name="Zapisz ocenę").click()
    expect(page.get_by_role("alert").filter(has_text="najwyżej 5000 znaków")).to_be_visible()
    expect(page.get_by_label("Uzasadnienie oceny")).to_have_value(long_text)
    expect(rating_items(page)).to_have_count(0)

    page.get_by_label("Dodaj komentarz").fill(long_text)
    page.get_by_role("button", name="Zapisz komentarz").click()
    expect(page.get_by_role("alert").filter(has_text="najwyżej 5000 znaków")).to_be_visible()
    expect(page.get_by_label("Dodaj komentarz")).to_have_value(long_text)
    expect(comment_items(page)).to_have_count(0)


def test_clip_comments_are_added_edited_cancelled_and_deleted(vue_ui, clip_world):
    _, clip_id = clip_world
    page = vue_ui.page("admin")
    page.goto(f"/clips/{clip_id}")
    expect(page.locator("#komentarze")).to_contain_text("Brak komentarzy.")
    box = page.get_by_label("Dodaj komentarz")
    box.fill("Pierwsza linia\nDruga linia <b>nie jest HTML</b>")
    page.get_by_role("button", name="Zapisz komentarz").click()
    comment = comment_items(page)
    expect(comment).to_have_count(1)
    expect(comment).to_contain_text("Adam Admin")
    expect(comment.locator(".feedback-text")).to_have_text("Pierwsza linia\nDruga linia <b>nie jest HTML</b>",
                                                          use_inner_text=True)
    assert comment.locator("b").count() == 0
    expect(box).to_have_value("")

    comment.get_by_role("button", name="Edytuj komentarz").click()
    expect(page.get_by_label("Edytuj komentarz")).to_have_value("Pierwsza linia\nDruga linia <b>nie jest HTML</b>")
    page.get_by_label("Edytuj komentarz").fill("zmieniona w trakcie edycji")
    page.get_by_role("button", name="Anuluj").click()
    expect(comment.locator(".feedback-text")).to_contain_text("Pierwsza linia")
    expect(page.get_by_label("Dodaj komentarz")).to_have_value("")

    comment.get_by_role("button", name="Edytuj komentarz").click()
    page.get_by_label("Edytuj komentarz").fill("Poprawiony komentarz")
    page.get_by_role("button", name="Zapisz komentarz").click()
    expect(comment.locator(".feedback-text")).to_have_text("Poprawiony komentarz")
    expect(page.get_by_label("Dodaj komentarz")).to_have_value("")

    page.reload()
    expect(comment_items(page)).to_have_count(1)
    comment.get_by_role("button", name="Usuń komentarz").click()
    page.get_by_role("dialog").get_by_role("button", name="Anuluj").click()
    expect(comment_items(page)).to_have_count(1)
    comment.get_by_role("button", name="Usuń komentarz").click()
    page.get_by_role("dialog").get_by_role("button", name="Usuń").click()
    expect(comment_items(page)).to_have_count(0)
    expect(page.locator("#komentarze")).to_contain_text("Brak komentarzy.")
    page.reload()
    expect(page.locator("#komentarze")).to_contain_text("Brak komentarzy.")


def test_match_comments_follow_the_permissions(vue_ui, clip_world):
    match_id, _ = clip_world
    author = vue_ui.page("referee")  # any signed-in user may comment, here a referee of the crew
    author.goto(f"/matches/{match_id}")
    author.get_by_label("Dodaj komentarz").fill("Komentarz sędziego")
    author.get_by_role("button", name="Zapisz komentarz").click()
    mine = author.locator("#komentarze .q-item")
    expect(mine).to_have_count(1)
    expect(mine).to_contain_text("Roman Sędzia")
    expect(mine.get_by_role("button", name="Edytuj")).to_be_visible()

    admin = vue_ui.page("admin")  # an admin deletes but cannot rewrite somebody else's words
    admin.goto(f"/matches/{match_id}")
    theirs = admin.locator("#komentarze .q-item")
    expect(theirs).to_contain_text("Komentarz sędziego")
    expect(theirs.get_by_role("button", name="Edytuj")).to_have_count(0)
    expect(theirs.get_by_role("button", name="Usuń")).to_have_count(1)

    outsider = vue_ui.page("outsider")  # reads, has no controls
    outsider.goto(f"/matches/{match_id}")
    expect(outsider.locator("#komentarze .q-item")).to_contain_text("Komentarz sędziego")
    expect(outsider.locator("#komentarze .q-item").get_by_role("button")).to_have_count(0)

    author.get_by_role("button", name="Edytuj").click()
    author.get_by_label("Edytuj komentarz").fill("Komentarz sędziego, poprawiony")
    author.get_by_role("button", name="Zapisz komentarz").click()
    expect(mine).to_contain_text("poprawiony")

    theirs.get_by_role("button", name="Usuń").click()
    admin.get_by_role("dialog").get_by_role("button", name="Usuń komentarz").click()
    expect(admin.locator("#komentarze .q-item")).to_have_count(0)
    expect(admin.locator("#komentarze")).to_contain_text("Brak komentarzy.")


def test_the_rating_filter_in_the_clip_library(vue_ui, vue_server, clip_world):
    match_id, rated = clip_world
    video_id = vue_server.clip(rated).video_id
    vue_server.insert_clip(video_id, 60.0, official="U1", category="aut", described=True, description="Bez oceny")
    coach = vue_ui.page("coach")
    coach.goto(f"/clips/{rated}")
    choose(coach, "Ocena", "dyskusyjna")
    coach.get_by_role("button", name="Zapisz ocenę").click()
    expect(rating_items(coach)).to_have_count(1)

    page = vue_ui.page("referee")
    page.goto(f"/clips?match_id={match_id}")
    expect(page.locator(".clip-result")).to_have_count(2)
    expect(page.locator(".clip-result").filter(has_text="Przekroczenie linii")).to_contain_text("Oceny 1")
    expect(page.locator(".clip-result").filter(has_text="Bez oceny")).to_contain_text("Oceny 0")
    choose(page, "Ocena", "bez ocen")
    page.get_by_role("button", name="Filtruj").click()
    expect(page).to_have_url(re.compile("rating=none"))
    expect(page.locator(".clip-result")).to_have_count(1)
    expect(page.locator(".clip-result")).to_contain_text("Bez oceny")
    page.goto(f"/clips?match_id={match_id}&rating=any")
    expect(page.locator(".clip-result")).to_have_count(1)
    expect(page.locator(".clip-result")).to_contain_text("Przekroczenie linii")
    page.goto(f"/clips?match_id={match_id}&rating=incorrect")
    expect(page.get_by_text("Brak klipów dla wybranych filtrów.")).to_be_visible()


def test_the_match_page_refresh_does_not_wipe_a_comment_being_typed_or_an_edit(vue_ui, vue_server):
    match_id = vue_server.make_match()
    video_id = vue_server.make_ready_video(match_id)
    with vue_server.db() as db:
        db.get(Video, video_id).status = "processing"  # a recording in conversion makes the page poll
        db.add(Comment(match_id=match_id, author_id=vue_server.users["admin"], body="Istniejący komentarz",
                   workspace_id=DEFAULT_WORKSPACE_ID))
        db.commit()

    page = vue_ui.page("admin")
    polls = []
    page.on("request", lambda r: polls.append(r.url) if r.method == "GET" and r.resource_type in ("fetch", "xhr")
            and re.search(rf"/matches/{match_id}(\?|$)", r.url) else None)
    page.goto(f"/matches/{match_id}")
    expect(page.locator("#komentarze").get_by_text("Istniejący komentarz")).to_be_visible()
    box = page.get_by_label("Dodaj komentarz")
    box.fill("Rozpoczęty, niewysłany komentarz")
    box.focus()
    page.evaluate("document.querySelector('#komentarze').__zostaje = true")
    seen = len(polls)

    wait_until(page, lambda: len(polls) >= seen + 2, timeout=25, message="the match page did not refresh twice")
    assert page.evaluate("document.querySelector('#komentarze').__zostaje === true"), "the comments were re-rendered"
    expect(box).to_have_value("Rozpoczęty, niewysłany komentarz")
    expect(box).to_be_focused()

    page.locator("#komentarze").get_by_role("button", name="Edytuj").click()
    editor = page.get_by_label("Edytuj komentarz")
    editor.fill("Edycja w toku")
    editor.focus()
    seen = len(polls)
    wait_until(page, lambda: len(polls) >= seen + 2, timeout=25, message="the match page did not refresh twice")
    expect(editor).to_have_value("Edycja w toku")
    expect(editor).to_be_focused()


def test_the_rating_filter_on_the_match_clip_tab(vue_ui, vue_server):
    match_id = vue_server.make_match()
    video_id = vue_server.make_ready_video(match_id, content="full")
    rated = vue_server.insert_clip(video_id, 30.0, official="CC", category="kroki", described=True, file=True,
                                   description="Przekroczenie linii")
    vue_server.insert_clip(video_id, 60.0, official="U1", category="aut", described=True, file=True, description="Bez oceny")
    with vue_server.db() as db:
        db.add(Rating(clip_id=rated, coach_id=vue_server.users["coach"], verdict="debatable", comment="Sporne",
                  workspace_id=DEFAULT_WORKSPACE_ID))
        db.commit()

    page = vue_ui.page("referee")
    page.goto(f"/matches/{match_id}")
    expect(page.locator("#klipy .q-item")).to_have_count(2)
    page.evaluate("window.__bez_przeladowania = true")
    choose(page, "Ocena", "bez ocen")
    expect(page).to_have_url(re.compile(r"rating=none"))
    expect(page.locator("#klipy .q-item")).to_have_count(1)
    expect(page.locator("#klipy .q-item")).to_contain_text("Bez oceny")
    choose(page, "Ocena", "ma ocenę: dyskusyjna")
    expect(page.locator("#klipy .q-item")).to_have_count(1)
    expect(page.locator("#klipy .q-item")).to_contain_text("Przekroczenie linii")
    assert page.evaluate("window.__bez_przeladowania === true")


def test_the_feedback_screens_fit_a_phone_with_long_words(vue_ui, vue_server):
    match_id = vue_server.make_match()
    video_id = vue_server.make_ready_video(match_id, content="full")
    clip_id = vue_server.insert_clip(video_id, 30.0, official="CC", category="kroki", described=True, file=True,
                                     description="Przekroczenie linii")
    shutil.copy(vue_server.sample, vue_server.data_dir / vue_server.clip(clip_id).clip_path)
    for t in (60.0, 90.0):
        vue_server.insert_clip(video_id, t, official="U1", category="aut", described=True, file=True,
                               description="Długi opis klipu " * 8)
    long_word = "Superdługie" + "słowo" * 30
    with vue_server.db() as db:
        for key in ("admin", "referee", "coach"):
            user_id = vue_server.users[key]
            db.add(Comment(clip_id=clip_id, author_id=user_id, body=f"{long_word}\nDruga linia komentarza " * 3,
                           workspace_id=DEFAULT_WORKSPACE_ID))
            db.add(Comment(match_id=match_id, author_id=user_id, body=f"{long_word}\nDruga linia komentarza " * 3,
                           workspace_id=DEFAULT_WORKSPACE_ID))
        db.add(Rating(clip_id=clip_id, coach_id=vue_server.users["coach"], verdict="debatable", comment=long_word,
                      workspace_id=DEFAULT_WORKSPACE_ID))
        db.commit()

    page = vue_ui.page("coach", mobile=True, viewport={"width": 375, "height": 740})
    screens = [(f"/clips/{clip_id}", comment_items(page), 3), (f"/matches/{match_id}", comment_items(page), 3),
               (f"/clips?match_id={match_id}", page.locator(".clip-result"), 3)]
    for path, items, count in screens:
        page.goto(path)
        expect(items).to_have_count(count)
        result = overflow(page)
        assert result["scroll"] <= result["client"] and not result["bad"], (path, result)
    page.goto(f"/clips/{clip_id}")
    for selector in ("#oceny", "#komentarze", "textarea"):
        box = page.locator(selector).first.bounding_box()
        assert box and box["x"] >= 0 and box["x"] + box["width"] <= 376, (selector, box)
    comment_items(page).last.get_by_role("button", name="Edytuj komentarz").tap()
    result = overflow(page)
    assert result["scroll"] <= result["client"] and not result["bad"], result
    box = page.get_by_label("Edytuj komentarz").bounding_box()
    assert box["x"] + box["width"] <= 376
