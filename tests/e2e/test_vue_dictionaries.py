"""The admin dictionaries on the Vue host: leagues (rename, merge, order, deactivate, delete) and clip categories
(ported from test_admin_panel.py; tags are covered in test_vue_clips.py, the log tabs in test_vue_admin.py).
"""
import re

from playwright.sync_api import expect


def entry(page, name: str):
    return page.locator(".q-item").filter(has=page.get_by_text(name, exact=True))


def names(page) -> list[str]:
    return page.locator(".q-item .q-item__label:first-child").all_inner_texts()


def add_entry(page, name: str, group: str | None = None, aliases: str | None = None) -> None:
    page.get_by_role("button", name="Dodaj pozycję").click()
    page.get_by_label("Nazwa", exact=True).fill(name)
    if group:
        page.get_by_label("Grupa", exact=True).click()
        page.get_by_role("option", name=group, exact=True).click()
    if aliases is not None:
        page.get_by_label("Aliasy (po przecinku)").fill(aliases)
    page.get_by_role("button", name="Zapisz", exact=True).click()


def rename(page, name: str, new_name: str, merge: bool = False) -> None:
    entry(page, name).get_by_role("button", name="Edytuj").click()
    page.get_by_label("Nazwa", exact=True).fill(new_name)
    if merge:
        page.get_by_label("Połącz z istniejącą ligą o tej nazwie").check()
    page.get_by_role("button", name="Zapisz", exact=True).click()


def test_a_league_is_added_renamed_by_a_coach_and_the_match_form_offers_it(vue_ui):
    vue_ui.allow("status of 409")
    admin = vue_ui.page("admin")
    admin.goto("/admin/leagues")
    expect(admin.get_by_role("heading", name="Ligi", exact=True)).to_be_visible()
    add_entry(admin, "Liga Panelowa")
    expect(admin.get_by_role("status").filter(has_text="Dodano ligę „Liga Panelowa”")).to_be_visible()
    expect(entry(admin, "Liga Panelowa")).to_contain_text("Aktywna")
    add_entry(admin, "liga panelowa")
    expect(admin.get_by_role("alert").filter(has_text="już istnieje")).to_be_visible()

    coach = vue_ui.page("coach")
    coach.goto("/admin/leagues")
    expect(coach.get_by_role("tab", name="Ligi")).to_be_visible()
    expect(coach.get_by_role("tab", name="Użytkownicy")).to_have_count(0)
    expect(coach.get_by_role("tab", name="Retencja i dysk")).to_have_count(0)
    rename(coach, "Liga Panelowa", "Liga Przemianowana")
    expect(coach.get_by_role("status").filter(has_text="Zapisano ligę „Liga Przemianowana”")).to_be_visible()
    expect(entry(coach, "Liga Panelowa")).to_have_count(0)

    referee = vue_ui.page("referee")
    referee.goto("/matches/new")
    referee.get_by_label("Liga", exact=True).click()
    options = referee.get_by_role("option").all_inner_texts()
    assert "Liga Przemianowana" in options and "Liga Panelowa" not in options, options
    referee.get_by_role("option", name="Liga Przemianowana", exact=True).click()
    referee.get_by_label("Data meczu").fill("2026-10-31")
    referee.get_by_label("Nazwa drużyny").first.fill("Panelowi")
    referee.get_by_label("Imię i nazwisko").nth(1).fill("Piotr Partner")  # U1; the first slot is the referee
    referee.get_by_role("button", name="Zapisz mecz").click()
    expect(referee).to_have_url(re.compile(r"/matches/\d+$"))
    expect(referee.get_by_text("Liga Przemianowana").first).to_be_visible()

    coach.reload()  # the match uses it now: only deactivating is offered
    used = entry(coach, "Liga Przemianowana")
    expect(used).to_contain_text("Mecze: 1")
    expect(used.get_by_role("button", name="Usuń")).to_have_count(0)
    expect(used.get_by_role("button", name="Dezaktywuj")).to_be_visible()


def test_renaming_a_league_to_another_one_needs_the_merge_and_moves_the_matches(vue_ui, vue_server):
    vue_ui.allow("status of 409")
    vue_server.add_league("Liga Scalana A")
    vue_server.add_league("Liga Scalana B")
    in_a = vue_server.make_match(level="Liga Scalana A")
    in_b = vue_server.make_match(level="Liga Scalana B")
    admin = vue_ui.page("admin")
    admin.goto("/admin/leagues")

    rename(admin, "Liga Scalana A", "liga scalana b")  # without the confirmation nothing moves
    expect(admin.get_by_role("alert").filter(has_text="aby połączyć ligi, potwierdź scalenie")).to_be_visible()
    assert vue_server.match_level(in_a) == "Liga Scalana A"
    expect(entry(admin, "Liga Scalana A")).to_have_count(1)

    admin.get_by_label("Połącz z istniejącą ligą o tej nazwie").check()
    admin.get_by_role("button", name="Zapisz", exact=True).click()
    expect(admin.get_by_role("status").filter(has_text="Połączono z ligą „Liga Scalana B” — przeniesiono mecze: 1")).to_be_visible()
    expect(entry(admin, "Liga Scalana A")).to_have_count(0)
    expect(entry(admin, "Liga Scalana B")).to_contain_text("Mecze: 2")
    assert vue_server.match_level(in_a) == vue_server.match_level(in_b) == "Liga Scalana B"

    rename(admin, "Liga Scalana B", "Liga Scalona")  # an ordinary rename needs no confirmation
    expect(admin.get_by_role("status").filter(has_text="Zapisano ligę „Liga Scalona” (zmieniono mecze: 2)")).to_be_visible()
    assert vue_server.match_level(in_a) == "Liga Scalona"


def test_a_league_is_reordered_deactivated_hidden_from_the_match_form_and_deleted(vue_ui, vue_server):
    vue_server.add_league("Liga Kolejna 1")
    vue_server.add_league("Liga Kolejna 2")
    admin = vue_ui.page("admin")
    admin.goto("/admin/leagues")
    expect(entry(admin, "Liga Kolejna 2")).to_have_count(1)
    assert names(admin).index("Liga Kolejna 1") < names(admin).index("Liga Kolejna 2")
    entry(admin, "Liga Kolejna 2").get_by_role("button", name="Przesuń wyżej").click()
    admin.wait_for_function("""() => {
        const names = [...document.querySelectorAll('.q-item .q-item__label:first-child')].map(e => e.textContent);
        return names.indexOf('Liga Kolejna 2') < names.indexOf('Liga Kolejna 1');
    }""")
    entry(admin, "Liga Kolejna 1").get_by_role("button", name="Dezaktywuj").click()
    expect(entry(admin, "Liga Kolejna 1")).to_contain_text("Nieaktywna")

    page = vue_ui.page("admin")
    page.goto("/matches/new")
    page.get_by_label("Liga", exact=True).click()
    options = page.get_by_role("option").all_inner_texts()
    assert "Liga Kolejna 2" in options and "Liga Kolejna 1" not in options, options

    entry(admin, "Liga Kolejna 2").get_by_role("button", name="Usuń").click()
    admin.get_by_role("dialog").get_by_role("button", name="Anuluj").click()
    expect(entry(admin, "Liga Kolejna 2")).to_have_count(1)
    entry(admin, "Liga Kolejna 2").get_by_role("button", name="Usuń").click()
    admin.get_by_role("dialog").get_by_role("button", name="Usuń").click()
    expect(entry(admin, "Liga Kolejna 2")).to_have_count(0)
    expect(entry(admin, "Liga Kolejna 1")).to_have_count(1)


def test_a_category_is_added_with_aliases_deactivated_and_the_describe_form_loses_it(vue_ui, vue_server):
    vue_ui.allow("status of 4(09|22)")
    match_id = vue_server.make_match()
    video_id = vue_server.make_ready_video(match_id, content="Q1")
    vue_server.set_mark(video_id, "Q1", 0.0)
    fresh = vue_server.insert_clip(video_id, 20.0, status="new")

    admin = vue_ui.page("admin")
    admin.goto("/admin/categories")
    expect(admin.get_by_role("heading", name="Kategorie klipów")).to_be_visible()
    add_entry(admin, "Faul w ataku", aliases="krok")  # an alias of another category is refused
    expect(admin.get_by_role("alert").filter(has_text="„krok” jest już używany przez kategorię „kroki”")).to_be_visible()
    expect(admin.get_by_label("Nazwa", exact=True)).to_have_value("Faul w ataku")
    admin.get_by_label("Aliasy (po przecinku)").fill("faul atakujacego")
    admin.get_by_role("button", name="Zapisz", exact=True).click()
    expect(admin.get_by_role("status").filter(has_text="Dodano kategorię „Faul w ataku”")).to_be_visible()
    expect(entry(admin, "Faul w ataku")).to_contain_text("Aktywna")
    expect(entry(admin, "Faul w ataku")).to_contain_text("faul atakujacego")

    page = vue_ui.page("admin")
    page.goto(f"/clips/{fresh}")
    page.get_by_role("button", name="Edytuj opis").click()
    page.get_by_label("Kategoria", exact=True).click()
    expect(page.get_by_role("option", name="Faul w ataku", exact=True)).to_have_count(1)
    page.keyboard.press("Escape")

    described = vue_server.insert_clip(video_id, 30.0, official="CC", category="Faul w ataku", described=True)
    entry(admin, "Faul w ataku").get_by_role("button", name="Dezaktywuj").click()
    expect(entry(admin, "Faul w ataku")).to_contain_text("Nieaktywna")
    page.reload()
    page.get_by_role("button", name="Edytuj opis").click()
    page.get_by_label("Kategoria", exact=True).click()
    expect(page.get_by_role("option", name="Faul w ataku", exact=True)).to_have_count(0)
    page.keyboard.press("Escape")
    page.goto(f"/clips/{described}")
    expect(page.locator(".clip-facts")).to_contain_text("Faul w ataku")  # a used category stays on its clips
    expect(entry(admin, "Faul w ataku").get_by_role("button", name="Usuń")).to_have_count(0)

    # the protected entry offers neither
    expect(entry(admin, "własna").get_by_role("button", name=re.compile("Dezaktywuj|Usuń"))).to_have_count(0)

    add_entry(admin, "Tymczasowa")
    entry(admin, "Tymczasowa").get_by_role("button", name="Usuń").click()
    admin.get_by_role("dialog").get_by_role("button", name="Usuń").click()
    expect(admin.get_by_role("status").filter(has_text="Usunięto kategorię „Tymczasowa”")).to_be_visible()
    expect(entry(admin, "Tymczasowa")).to_have_count(0)
    entry(admin, "Faul w ataku").get_by_role("button", name="Aktywuj").click()
    expect(entry(admin, "Faul w ataku")).to_contain_text("Aktywna")


def test_a_coach_edits_a_category_and_a_referee_has_no_administration(vue_ui):
    vue_ui.allow("status of 403")
    coach = vue_ui.page("coach")
    coach.goto("/matches")
    coach.get_by_role("link", name="Administracja").first.click()
    expect(coach).to_have_url(re.compile(r"/admin/categories$"))
    expect(coach.get_by_role("tab", name="Kategorie")).to_be_visible()
    expect(coach.get_by_role("tab", name="Elementy arkusza")).to_be_visible()
    add_entry(coach, "Faul trenera")
    expect(coach.get_by_role("status").filter(has_text="Dodano kategorię „Faul trenera”")).to_be_visible()
    entry(coach, "Faul trenera").get_by_role("button", name="Edytuj").click()
    coach.get_by_label("Nazwa", exact=True).fill("Faul trenera 2")
    coach.get_by_role("button", name="Zapisz", exact=True).click()
    expect(coach.get_by_role("status").filter(has_text="Zapisano kategorię „Faul trenera 2”")).to_be_visible()
    expect(entry(coach, "Faul trenera 2")).to_have_count(1)

    referee = vue_ui.page("referee")
    referee.goto("/matches")
    expect(referee.get_by_role("link", name="Administracja")).to_have_count(0)
    referee.goto("/admin/categories")
    expect(referee.get_by_role("alert")).to_be_visible()
    expect(referee.get_by_role("tab")).to_have_count(0)
