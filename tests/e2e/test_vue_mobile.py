"""The new Vue screens on a phone: no sideways scrolling and touch-sized controls."""
import re
from types import SimpleNamespace

import pytest
from playwright.sync_api import expect

from tests.e2e.support import overflow

WIDTHS = [375, 390]
LONG = "Bardzo długi opis klipu z wieloma słowami " * 6
TARGETS_JS = """() => {
  const bad = [];
  for (const el of document.querySelectorAll("main button, main a[href], main input[type=checkbox], [role=dialog] button, .q-page button, .q-page a[href]")) {
    if (el.closest(".q-pagination")) continue;
    const r = el.getBoundingClientRect();
    const style = getComputedStyle(el);
    if (!r.width || !r.height || style.visibility === "hidden" || style.opacity === "0" && el.type !== "checkbox") continue;
    if (el.tagName === "A" && el.closest("p, li:not(.q-item), .q-item__label, .q-banner__content, .q-chip")) continue;  // links inside sentences
    if (r.height < 43.5 || r.width < 43.5) {
      bad.push(el.tagName.toLowerCase() + " " + (el.getAttribute("aria-label") || el.textContent.trim()).slice(0, 40)
        + " " + Math.round(r.width) + "x" + Math.round(r.height));
    }
  }
  return bad.slice(0, 12);
}"""


@pytest.fixture(scope="module")
def world(vue_server):
    vue_server.add_league("Liga mobilna")
    vue_server.remove_tags()
    dw = vue_server.add_tag("DW", "Double whistle")
    match_id = vue_server.make_match(level="II liga")
    video_id = vue_server.make_ready_video(match_id)
    for period, at in (("Q1", 5.0), ("Q2", 15.0), ("Q3", 25.0), ("Q4", 35.0)):
        vue_server.set_mark(video_id, period, at)
    clip_id = vue_server.insert_clip(video_id, 20.0, official="CC", category="kroki", described=True, file=True,
                                     description=LONG)
    vue_server.tag_clip(clip_id, dw)
    own_id = vue_server.add_standalone_clip(league="Liga mobilna", description=LONG)
    vue_server.tag_clip(own_id, dw)
    vue_server.add_audit_events("Operacja z bardzo długą nazwą " * 3, 3)
    vue_server.add_rejections(2)
    vue_server.add_upload("coach", match_id=match_id, filename="bardzo-dlugi-plik-" * 4 + ".mp4")
    return SimpleNamespace(match_id=match_id, video_id=video_id, clip_id=clip_id, own_id=own_id)


@pytest.mark.parametrize("width", WIDTHS)
def test_the_screens_fit_a_phone(vue_ui, world, width):
    page = vue_ui.page("admin", mobile=True, viewport={"width": width, "height": 844})
    rated = page.get_by_role("heading", name="Oceny szkoleniowców")
    # wait for data rather than "networkidle", which once timed out on a clip page (probably the video)
    screens = [
        ("/clips/new", page.get_by_label("Plik wideo")),
        ("/clips", page.locator(".clip-result").first),
        (f"/clips/{world.clip_id}", rated),
        (f"/clips/{world.own_id}", rated),
        (f"/matches/{world.match_id}", page.get_by_label("Dodaj komentarz")),
        ("/admin/tags", page.get_by_role("button", name="Usuń tag DW")),
        ("/admin/audit", page.get_by_role("list", name="Wpisy dziennika")),
        ("/admin/activity", page.get_by_role("list", name="Wgrywane pliki")),
        ("/admin/retention", page.get_by_role("list", name="Odrzucone uploady")),
    ]
    for path, ready in screens:
        page.goto(path)
        expect(ready).to_be_visible()
        result = overflow(page)
        assert result["scroll"] <= result["client"] and not result["bad"], (path, result)
        assert page.evaluate(TARGETS_JS) == [], path


@pytest.mark.parametrize("width", WIDTHS)
def test_the_forms_and_dialogs_fit_a_phone(vue_ui, world, width):
    page = vue_ui.page("admin", mobile=True, viewport={"width": width, "height": 844})
    page.goto(f"/clips/{world.own_id}")
    page.get_by_role("button", name="Edytuj opis").click()
    expect(page.get_by_label("Liga", exact=True)).to_be_visible()
    result = overflow(page)
    assert result["scroll"] <= result["client"] and not result["bad"], result
    assert page.evaluate(TARGETS_JS) == []

    page.goto("/admin/tags")
    page.get_by_role("button", name="Dodaj tag").click()
    expect(page.get_by_label("Skrót")).to_be_visible()
    assert overflow(page)["bad"] == [] and page.evaluate(TARGETS_JS) == []
    page.get_by_role("button", name="Usuń tag DW").click()
    dialog = page.get_by_role("dialog")
    expect(dialog).to_be_visible()
    box = dialog.bounding_box()
    assert box["x"] >= 0 and box["x"] + box["width"] <= width + 1
    page.wait_for_timeout(500)  # the dialog scales in
    assert page.evaluate(TARGETS_JS) == []
    dialog.get_by_role("button", name="Anuluj").click()

    page.goto("/clips")
    page.get_by_role("button", name="Pokaż filtry").click()
    expect(page.get_by_label("DW Double whistle")).to_be_visible()
    box = page.get_by_label("DW Double whistle").bounding_box()
    assert box["height"] >= 43.5
    assert overflow(page)["bad"] == [] and page.evaluate(TARGETS_JS) == []
    page.get_by_role("button", name="Ukryj filtry").click()
    assert re.search(r"/clips", page.url)


@pytest.mark.parametrize("width", WIDTHS)
def test_the_share_screens_fit_a_phone(vue_ui, world, width):
    page = vue_ui.page("coach", mobile=True, viewport={"width": width, "height": 844})
    page.goto(f"/matches/{world.match_id}")
    page.get_by_role("button", name="Udostępnij nagranie").click()
    expect(page.get_by_label("Link do nagrania")).to_be_visible()
    result = overflow(page)
    assert result["scroll"] <= result["client"] and not result["bad"], result
    assert page.evaluate(TARGETS_JS) == []
    visitor = vue_ui.page(mobile=True, viewport={"width": width, "height": 844})
    visitor.goto(page.get_by_label("Link do nagrania").input_value())
    expect(visitor.get_by_role("heading", name="Udostępnione nagranie")).to_be_visible()
    expect(visitor.get_by_role("link", name="Pobierz MP4")).to_be_visible()
    result = overflow(visitor)
    assert result["scroll"] <= result["client"] and not result["bad"], result
    assert visitor.evaluate(TARGETS_JS) == []
