"""Adding a clip without a match in the browser: the form, the upload, the conversion progress, the clip page
and the list marker, then the same screens on a phone.
"""
import re
from types import SimpleNamespace

import pytest
from playwright.sync_api import expect
from sqlalchemy import select

from app.models import Clip, Match
from tests.e2e.test_mobile import overflow

LEAGUE = "Liga klipów bez meczu"


@pytest.fixture(scope="module")
def league(server):
    server.add_league(LEAGUE)
    server.add_tag("DW", "Double whistle")
    return LEAGUE


def standalone_clips(ui) -> list[SimpleNamespace]:
    with ui.server.db() as db:
        clips = db.scalars(select(Clip).join(Match).where(Match.standalone.is_(True)).order_by(Clip.id))
        return [SimpleNamespace(
            id=c.id, level=c.match.level, function=c.official.function if c.official else None,
            referee_id=c.official.user_id if c.official else None, author_id=c.author_id,
            created_by=c.match.created_by, described=c.is_described, description=c.description,
            tags=[t.code for t in c.tags]) for c in clips]


def fill_form(page, ui, *, function="U1"):
    page.set_input_files("#upload-files", str(ui.server.sample))
    page.locator("#sc-league").select_option(LEAGUE)
    page.locator(f"input[name=function][value={function}]").check()
    page.locator("#sc-referee-user").select_option(label=ui.server.user_name("second"))
    page.locator("#category-select").select_option(label="kroki")
    page.get_by_label("DW Double whistle").check()
    page.locator("#description").fill("Trening: kroki po przechwycie")


def test_add_a_clip_without_a_match_end_to_end(ui, league):
    page = ui.page("referee")
    page.goto("/clips")
    page.get_by_role("link", name="Dodaj klip bez meczu").click()
    expect(page).to_have_url(re.compile(r"/clips/new$"))
    expect(page.get_by_role("heading", name="Dodaj klip bez meczu")).to_be_visible()

    page.get_by_role("button", name="Wgraj klip").click()  # required fields stop the empty form
    expect(page).to_have_url(re.compile(r"/clips/new$"))
    assert not standalone_clips(ui)

    fill_form(page, ui)
    page.get_by_label("cała obsada").check()
    expect(page.locator("#sc-referee")).to_be_hidden()
    page.locator("input[name=function][value=U1]").check()
    expect(page.locator("#sc-referee")).to_be_visible()
    page.get_by_role("button", name="Wgraj klip").click()

    expect(page.locator("#upload-progress .upload-row")).to_be_visible()
    expect(page.locator("#convert-status")).to_be_visible(timeout=30_000)
    expect(page).to_have_url(re.compile(r"/clips/\d+$"), timeout=90_000)

    clip = standalone_clips(ui)[-1]
    assert clip.level == LEAGUE and clip.function == "U1" and clip.created_by == ui.server.users["referee"]
    assert clip.referee_id == ui.server.users["second"] and clip.author_id == ui.server.users["referee"]
    assert clip.described and clip.description.startswith("Trening") and clip.tags == ["DW"]
    expect(page.get_by_role("heading", name=re.compile(LEAGUE))).to_contain_text("bez meczu")
    expect(page.locator("#clip-video")).to_be_visible(timeout=30_000)
    expect(page.locator("#clip-info")).to_contain_text("Ula Druga")
    expect(page.locator("#clip-info")).to_contain_text("kroki")
    expect(page.locator("#clip-tags .tag-badge")).to_have_text(["DW"])
    expect(page.get_by_role("link", name=re.compile("wszystkie klipy meczu|pokaż w pełnym"))).to_have_count(0)
    assert not page.locator('a[href^="/matches/"]').filter(has_not_text=re.compile("Mecze")).count()
    expect(page.get_by_role("link", name="Pobierz MP4")).to_be_visible()
    expect(page.locator(".clip-filename")).to_have_text(re.compile(r"Liga-klip.*_Druga_kroki_DW\.mp4"))

    page.goto("/clips")
    row = page.locator("#clips-list tbody tr").filter(has_text=LEAGUE)
    expect(row).to_have_count(1)
    expect(row).to_contain_text("bez meczu")
    page.locator("select[name=source]").select_option("standalone")
    expect(page).to_have_url(re.compile("source=standalone"))
    expect(page.locator("#clips-list tbody tr")).to_have_count(1)
    page.locator("select[name=source]").select_option("match")
    expect(page.locator("#clips-list tbody tr").filter(has_text=LEAGUE)).to_have_count(0)

    page.goto("/")  # no match appears for it
    expect(page.locator("#matches-list")).not_to_contain_text(LEAGUE)


def test_a_too_long_or_too_big_file_is_refused_with_a_message(ui, league):
    page = ui.page("referee")
    page.goto("/clips/new")
    page.evaluate("document.getElementById('upload-form').dataset.maxSeconds = '5'")  # the sample lasts 50 s
    page.set_input_files("#upload-files", str(ui.server.sample))
    expect(page.locator("#file-problem")).to_contain_text("Klip trwa 0:50, a najdłuższy dozwolony to 0:05")
    page.goto("/clips/new")
    page.evaluate("document.getElementById('upload-form').dataset.maxBytes = '1000'")
    page.set_input_files("#upload-files", str(ui.server.sample))
    expect(page.locator("#file-problem")).to_contain_text("limit to")


@pytest.mark.parametrize("width", [375, 390])
def test_the_form_and_the_clip_screens_fit_a_phone(ui, league, width):
    clip_id = ui.server.add_standalone_clip(league=LEAGUE, description="Długi opis " * 30)
    page = ui.page("coach", mobile=True, viewport={"width": width, "height": 844})
    paths = ["/clips/new", "/clips?source=standalone", f"/clips/{clip_id}"]
    for path in paths:
        page.goto(path)
        page.wait_for_load_state("networkidle")
        result = overflow(page)
        assert result["scroll"] <= result["client"] and not result["bad"], (path, result)
    page.goto("/clips/new")
    for selector in ("#upload-files", "#sc-league", "#category-select", "#description", "#btn-upload"):
        box = page.locator(selector).bounding_box()
        assert box["x"] >= 0 and box["x"] + box["width"] <= width + 1, (selector, box)
    page.get_by_label("cała obsada").check()
    expect(page.locator("#sc-referee")).to_be_hidden()
