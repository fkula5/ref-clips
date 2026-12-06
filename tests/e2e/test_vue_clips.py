"""Clip tags and clips without a match in the Vue interface: the dictionary tab, chips in
the clip form, badges and filters, then adding a clip without a match with the upload and the conversion.
"""
import json
import re
from types import SimpleNamespace

import pytest
from playwright.sync_api import expect
from sqlalchemy import select

from app.models import Clip, Match

LEAGUE = "Liga klipów Vue"


@pytest.fixture(scope="module")
def world(vue_server):
    vue_server.add_league(LEAGUE)
    match_id = vue_server.make_match(level="II liga")
    video_id = vue_server.make_ready_video(match_id)
    for period, at in (("Q1", 5.0), ("Q2", 15.0), ("Q3", 25.0), ("Q4", 35.0)):
        vue_server.set_mark(video_id, period, at)
    clip_id = vue_server.insert_clip(video_id, 20.0, official="CC", category="kroki", described=True, file=True,
                                     description="Opis klipu z tagami")
    other_id = vue_server.insert_clip(video_id, 40.0, official="U1", category="aut", described=True, file=True,
                                      description="Drugi klip")
    return SimpleNamespace(match_id=match_id, video_id=video_id, clip_id=clip_id, other_id=other_id)


def add_tag(page, code: str, name: str) -> None:
    page.get_by_role("button", name="Dodaj tag").click()
    page.get_by_label("Skrót").fill(code)
    page.get_by_label("Pełna nazwa").fill(name)
    page.get_by_role("button", name="Zapisz", exact=True).click()
    expect(page.get_by_role("status")).to_contain_text(f"Dodano tag {code.upper()} — {name}.")


def test_the_tag_dictionary_the_chips_the_badges_and_the_filters(vue_ui, vue_server, world):
    vue_server.remove_tags()
    vue_ui.allow("status of 409")  # the duplicate code below
    admin = vue_ui.page("admin")
    admin.goto("/admin/tags")
    expect(admin.get_by_role("heading", name="Tagi", exact=True)).to_be_visible()
    expect(admin.get_by_text("Brak tagów")).to_be_visible()
    add_tag(admin, "dw", "Double whistle")
    add_tag(admin, "HD", "Help defender")
    expect(admin.get_by_role("list", name="").locator(".info-category")).to_have_text(["DW", "HD"])
    admin.get_by_role("button", name="Przesuń wyżej: HD").click()
    expect(admin.locator(".q-item .info-category")).to_have_text(["HD", "DW"])
    admin.get_by_role("button", name="Edytuj tag HD").click()
    admin.get_by_label("Skrót").fill("")
    admin.get_by_label("Skrót").fill("hd2")
    admin.get_by_role("button", name="Zapisz", exact=True).click()
    expect(admin.get_by_role("status")).to_contain_text("Zapisano tag HD2.")
    admin.get_by_role("button", name="Edytuj tag HD2").click()
    admin.get_by_label("Skrót").fill("HD")
    admin.get_by_role("button", name="Zapisz", exact=True).click()
    expect(admin.get_by_role("status")).to_contain_text("Zapisano tag HD.")
    admin.get_by_role("button", name="Dodaj tag").click()  # a duplicate code is refused with the server's message
    admin.get_by_label("Skrót").fill("dw")
    admin.get_by_label("Pełna nazwa").fill("Inny")
    admin.get_by_role("button", name="Zapisz", exact=True).click()
    expect(admin.get_by_role("alert")).to_contain_text("już istnieje")

    coach = vue_ui.page("coach")
    coach.goto(f"/clips/{world.clip_id}")
    coach.get_by_role("button", name="Edytuj opis").click()
    dw, hd = coach.get_by_label("DW Double whistle"), coach.get_by_label("HD Help defender")
    expect(dw).not_to_be_checked()
    dw.check()
    hd.check()
    coach.get_by_role("button", name="Zapisz opis").click()
    expect(coach.get_by_role("button", name="Zapisz opis")).to_have_count(0)
    expect(coach.locator(".clip-facts .tag-badge")).to_have_text(["HD", "DW"])  # dictionary order
    assert sorted(vue_server.tag_codes(world.clip_id)) == ["DW", "HD"]
    coach.get_by_role("button", name="Edytuj opis").click()
    expect(dw).to_be_checked()
    dw.uncheck()
    coach.get_by_role("button", name="Zapisz opis").click()
    expect(coach.locator(".clip-facts .tag-badge")).to_have_text(["HD"])
    assert vue_server.tag_codes(world.clip_id) == ["HD"]

    filter_tag = vue_server.add_tag("XX", "Do filtra")
    vue_server.tag_clip(world.other_id, filter_tag)
    vue_server.tag_clip(world.clip_id, filter_tag)
    library = vue_ui.page("coach")
    library.goto(f"/clips?match_id={world.match_id}")  # other modules leave their clips on the shared server
    expect(library.locator(".clip-result")).to_have_count(2)
    library.get_by_label("XX Do filtra").check()
    library.get_by_role("button", name="Filtruj").click()
    expect(library).to_have_url(re.compile(r"[?&]tag=\d+"))
    expect(library.locator(".clip-result")).to_have_count(2)
    expect(library.locator(".clip-result .tag-badge", has_text="XX")).to_have_count(2)
    vue_server.tag_clip(world.clip_id)  # the first clip loses its tags
    library.reload()
    expect(library.locator(".clip-result")).to_have_count(1)
    expect(library.locator(".clip-result")).to_contain_text("Drugi klip")

    library.goto(f"/matches/{world.match_id}")
    expect(library.get_by_role("heading", name="Klipy (2)")).to_be_visible()
    library.get_by_label("XX Do filtra").check()
    expect(library.get_by_text("Pokazano 1 z 2.")).to_be_visible()
    expect(library).to_have_url(re.compile(r"[?&]tag=\d+"))
    expect(library.locator("#klipy .tag-badge")).to_have_text(["XX"])
    library.get_by_label("XX Do filtra").uncheck()
    expect(library.get_by_text("Pokazano 1 z 2.")).to_have_count(0)
    vue_server.remove_tags()


def standalone_clips(server) -> list[SimpleNamespace]:
    with server.db() as db:
        clips = db.scalars(select(Clip).join(Match).where(Match.standalone.is_(True)).order_by(Clip.id))
        return [SimpleNamespace(
            id=c.id, level=c.match.level, function=c.official.function if c.official else None,
            referee_id=c.official.user_id if c.official else None, author_id=c.author_id,
            described=c.is_described, description=c.description, tags=[t.code for t in c.tags]) for c in clips]


def choose(page, label: str, option: str) -> None:
    page.get_by_label(label, exact=True).click()
    page.get_by_role("option", name=option, exact=True).click()


def test_add_a_clip_without_a_match_end_to_end(vue_ui, vue_server, world):
    vue_server.remove_tags()
    vue_server.add_tag("DW", "Double whistle")
    page = vue_ui.page("referee")
    page.goto("/clips")
    page.get_by_role("link", name="Dodaj klip bez meczu").click()
    expect(page).to_have_url(re.compile(r"/clips/new$"))
    expect(page.get_by_role("heading", name="Dodaj klip bez meczu")).to_be_visible()

    page.get_by_role("button", name="Wgraj klip").click()  # required fields stop the empty form
    expect(page.get_by_text("Wybierz plik wideo.")).to_be_visible()
    assert not standalone_clips(vue_server)

    page.locator("input[type=file]").set_input_files(str(vue_server.sample))
    choose(page, "Liga", LEAGUE)
    page.get_by_label("cała obsada").check()
    expect(page.get_by_label("Konto sędziego")).to_have_count(0)
    page.get_by_label("U1 (drugi)").check()
    choose(page, "Konto sędziego", vue_server.user_name("second"))
    choose(page, "Kategoria", "kroki")
    page.get_by_label("DW Double whistle").check()
    page.get_by_label("Opis (opcjonalnie)").fill("Trening: kroki po przechwycie")
    page.get_by_role("button", name="Wgraj klip").click()

    expect(page.get_by_text(re.compile("Wgrywanie: |Klip czeka w kolejce|Konwersja klipu"))).to_be_visible(timeout=30_000)
    expect(page).to_have_url(re.compile(r"/clips/\d+$"), timeout=90_000)

    clip = standalone_clips(vue_server)[-1]
    assert clip.level == LEAGUE and clip.function == "U1" and clip.referee_id == vue_server.users["second"]
    assert clip.author_id == vue_server.users["referee"] and clip.described and clip.tags == ["DW"]
    assert clip.description.startswith("Trening")
    expect(page.get_by_role("heading", name=LEAGUE)).to_be_visible()
    expect(page.get_by_text("Klip dodany bez meczu")).to_be_visible()
    expect(page.locator("video-player video")).to_be_visible(timeout=30_000)
    facts = page.locator(".clip-facts")
    expect(facts).to_contain_text("Ula Druga")
    expect(facts).to_contain_text("kroki")
    expect(page.locator(".clip-facts .tag-badge")).to_have_text(["DW"])
    expect(page.get_by_role("link", name=re.compile("pełnym nagraniu"))).to_have_count(0)
    expect(page.get_by_role("link", name="Wróć do klipów")).to_be_visible()
    expect(page.get_by_role("link", name=re.compile("Poprzedni|Następny"))).to_have_count(0)
    expect(page.get_by_role("link", name="Pobierz MP4")).to_be_visible()

    page.get_by_role("button", name="Edytuj opis").click()  # the author edits the header
    expect(page.get_by_label("Liga", exact=True)).to_be_visible()
    page.get_by_label("cała obsada").check()
    expect(page.get_by_label("Konto sędziego")).to_have_count(0)
    page.get_by_role("button", name="Zapisz opis").click()
    expect(page.get_by_role("button", name="Zapisz opis")).to_have_count(0)
    assert standalone_clips(vue_server)[-1].function is None

    page.goto("/clips")
    row = page.locator(".clip-result").filter(has_text=LEAGUE)
    expect(row).to_have_count(1)
    expect(row).to_contain_text("bez meczu")
    choose(page, "Źródło", "bez meczu")
    page.get_by_role("button", name="Filtruj").click()
    expect(page).to_have_url(re.compile("source=standalone"))
    expect(page.locator(".clip-result")).to_have_count(1)
    page.locator(".clip-result a.clip-title").click()
    expect(page).to_have_url(re.compile(r"/clips/\d+\?.*source=standalone"))
    expect(page.get_by_role("heading", name=LEAGUE)).to_be_visible()
    page.goto("/clips")
    choose(page, "Źródło", "z meczów")
    page.get_by_role("button", name="Filtruj").click()
    expect(page.locator(".clip-result").filter(has_text=LEAGUE)).to_have_count(0)

    page.goto("/matches")
    expect(page.locator(".match-list")).not_to_contain_text(LEAGUE)

    deleter = vue_ui.page("referee")
    deleter.goto(f"/clips/{clip.id}")
    deleter.get_by_role("button", name="Usuń klip").click()
    deleter.get_by_role("dialog").get_by_role("button", name="Usuń klip").click()
    expect(deleter).to_have_url(re.compile(r"/clips$"))
    assert not [c for c in standalone_clips(vue_server) if c.id == clip.id]
    vue_server.remove_tags()


def test_a_too_long_or_too_big_file_is_refused_before_sending(vue_ui, vue_server, world):
    page = vue_ui.page("referee")
    before = len(standalone_clips(vue_server))

    def limited(**limits):
        def handle(route):
            if route.request.resource_type == "fetch" or "json" in route.request.headers.get("accept", ""):
                response = route.fetch()
                body = response.json()
                body.update(limits)
                route.fulfill(response=response, body=json.dumps(body))
            else:
                route.continue_()
        return handle

    page.route("**/clips/new", limited(max_seconds=5))
    page.goto("/clips/new")
    page.locator("input[type=file]").set_input_files(str(vue_server.sample))
    expect(page.get_by_role("alert").filter(has_text="Klip trwa 0:50, a najdłuższy dozwolony to 0:05")).to_be_visible(timeout=15_000)
    expect(page.get_by_role("button", name="Wgraj klip")).to_be_disabled()
    page.unroute("**/clips/new")
    page.route("**/clips/new", limited(max_bytes=1000))
    page.goto("/clips/new")
    page.locator("input[type=file]").set_input_files(str(vue_server.sample))
    expect(page.get_by_role("alert").filter(has_text="limit to")).to_be_visible()
    assert len(standalone_clips(vue_server)) == before
