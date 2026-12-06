"""The match form (create, edit, duplicate person, crew rules), the scoresheet card and the 404/403 answers on the
Vue host.
"""
import re

import pytest
from playwright.sync_api import expect

from tests.e2e.support import PDF_TINY, PNG_1X1


@pytest.fixture(scope="module", autouse=True)
def leagues(vue_server):
    for name in ("Liga Formularzowa", "Liga Zachowana"):
        vue_server.add_league(name)
    vue_server.add_league("Liga Wycofana", active=False)


def choose(page, label: str, option: str, *, within=None) -> None:
    (within or page).get_by_label(label, exact=True).click()
    page.get_by_role("option", name=option, exact=True).click()


def slot(page, name: str):
    return page.locator("section").filter(has=page.get_by_role("heading", name=re.compile(rf"^{name}\b"))).last


def fill_basics(page, level="Liga Formularzowa") -> None:
    page.get_by_label("Data meczu").fill("2026-10-30")
    choose(page, "Liga", level)
    page.get_by_label("Nazwa drużyny").first.fill("Arka")
    page.get_by_label("Kolor strojów").first.fill("czerwone")
    page.get_by_label("Nazwa drużyny").last.fill("Bałtyk")
    page.get_by_label("Kolor strojów").last.fill("niebieskie")


def test_new_match_with_crew_from_an_account_and_a_typed_name(vue_ui):
    page = vue_ui.page("admin")
    page.goto("/matches/new")
    expect(page.get_by_role("heading", name="Dodaj mecz")).to_be_visible()
    page.get_by_label("Liga", exact=True).click()
    options = page.get_by_role("option").all_inner_texts()
    assert "Liga Formularzowa" in options and "Liga Wycofana" not in options
    page.keyboard.press("Escape")
    cc = slot(page, "CC")
    cc.get_by_label("Konto sędziego").click()
    names = page.get_by_role("option").all_inner_texts()
    assert "Roman Sędzia" in names and "Ula Druga" in names and "Adam Admin" not in names
    page.keyboard.press("Escape")

    fill_basics(page)
    choose(page, "Konto sędziego", "Roman Sędzia", within=cc)
    expect(cc.get_by_label("Imię i nazwisko")).to_be_disabled()  # an account replaces a typed name
    slot(page, "U1").get_by_label("Imię i nazwisko").fill("Jan Wpisany")
    choose(page, "Konto sędziego", "Ula Druga", within=slot(page, "U2"))
    page.get_by_role("button", name="Zapisz mecz").click()

    expect(page).to_have_url(re.compile(r"/matches/\d+$"))
    expect(page.get_by_role("heading", name="Arka – Bałtyk")).to_be_visible()
    expect(page.get_by_text("Liga Formularzowa", exact=True)).to_be_visible()
    officials = page.locator(".crew-chip")
    expect(officials).to_have_count(3)
    expect(officials.nth(0)).to_have_text(re.compile(r"^CC\s*Roman Sędzia(konto)?(to Ty)?$"))
    expect(officials.nth(0).get_by_role("link", name="Roman Sędzia")).to_be_visible()  # an account links to the profile
    expect(officials.nth(1)).to_have_text(re.compile(r"^U1\s*Jan Wpisany(bez konta)?$"))
    expect(officials.nth(1).get_by_role("link")).to_have_count(0)  # a typed name has no profile
    expect(officials.nth(2)).to_have_text(re.compile(r"^U2\s*Ula Druga(konto)?$"))


def test_duplicate_person_error_keeps_the_values(vue_ui):
    vue_ui.allow(r"status of 422")
    page = vue_ui.page("admin")
    page.goto("/matches/new")
    fill_basics(page, level="Liga Zachowana")
    choose(page, "Konto sędziego", "Roman Sędzia", within=slot(page, "CC"))
    choose(page, "Konto sędziego", "Roman Sędzia", within=slot(page, "U1"))
    slot(page, "U2").get_by_label("Imię i nazwisko").fill("Ktoś Trzeci")
    page.get_by_role("button", name="Zapisz mecz").click()

    expect(page.get_by_role("alert")).to_have_text("To samo konto nie może zajmować dwóch pozycji w obsadzie.")
    expect(page.get_by_role("heading", name="Dodaj mecz")).to_be_visible()
    expect(page.get_by_label("Data meczu")).to_have_value("2026-10-30")
    expect(page.get_by_label("Liga", exact=True)).to_have_value("Liga Zachowana")
    expect(page.get_by_label("Nazwa drużyny").first).to_have_value("Arka")
    expect(page.get_by_label("Kolor strojów").last).to_have_value("niebieskie")
    expect(slot(page, "U2").get_by_label("Imię i nazwisko")).to_have_value("Ktoś Trzeci")

    choose(page, "Konto sędziego", "Ula Druga", within=slot(page, "U1"))
    page.get_by_role("button", name="Zapisz mecz").click()
    expect(page).to_have_url(re.compile(r"/matches/\d+$"))


def test_typed_name_duplicating_an_account_of_the_same_person(vue_ui):
    vue_ui.allow(r"status of 422")
    page = vue_ui.page("admin")
    page.goto("/matches/new")
    fill_basics(page)
    choose(page, "Konto sędziego", "Roman Sędzia", within=slot(page, "CC"))
    slot(page, "U1").get_by_label("Imię i nazwisko").fill("roman sedzia")
    page.get_by_role("button", name="Zapisz mecz").click()
    expect(page.get_by_role("alert")).to_contain_text("to ta sama osoba")
    expect(slot(page, "U1").get_by_label("Imię i nazwisko")).to_have_value("roman sedzia")


def test_referee_creating_a_match_is_in_the_crew(vue_ui):
    page = vue_ui.page("referee")
    page.goto("/matches/new")
    expect(slot(page, "CC").get_by_label("Konto sędziego")).to_have_value("Roman Sędzia")  # pre-filled with the creator
    fill_basics(page)
    slot(page, "U1").get_by_label("Imię i nazwisko").fill("Piotr Partner")
    page.get_by_role("button", name="Zapisz mecz").click()
    expect(page).to_have_url(re.compile(r"/matches/\d+$"))
    expect(page.locator(".crew-chip").first).to_have_text(re.compile(r"^CC\s*Roman Sędzia(konto)?(to Ty)?$"))
    expect(page.get_by_role("heading", name="Protokół meczu")).to_be_visible()
    expect(page.get_by_label("Pliki protokołu")).to_be_attached()  # the crew can add the scoresheet


def test_referee_cannot_save_a_match_without_themself_in_the_crew(vue_ui):
    vue_ui.allow(r"status of 403")
    page = vue_ui.page("referee")
    page.goto("/matches/new")
    fill_basics(page)
    choose(page, "Konto sędziego", "Ula Druga", within=slot(page, "CC"))
    slot(page, "U1").get_by_label("Imię i nazwisko").fill("Piotr Partner")
    page.get_by_role("button", name="Zapisz mecz").click()
    expect(page.get_by_role("alert")).to_be_visible()
    expect(page.get_by_role("heading", name="Dodaj mecz")).to_be_visible()
    expect(page.get_by_label("Nazwa drużyny").first).to_have_value("Arka")


def test_editing_a_match_keeps_a_level_that_is_no_longer_active(vue_ui, vue_server):
    vue_server.add_league("Liga Aktywna")
    match_id = vue_server.make_match(level="Liga Dawna")
    page = vue_ui.page("admin")
    page.goto(f"/matches/{match_id}/edit")
    expect(page.get_by_role("heading", name="Edytuj mecz")).to_be_visible()
    expect(page.get_by_label("Liga", exact=True)).to_have_value("Liga Dawna (nieaktywna)")
    page.get_by_label("Nazwa drużyny").first.fill("Zmieniona")
    page.get_by_role("button", name="Zapisz mecz").click()
    expect(page).to_have_url(re.compile(rf"/matches/{match_id}$"))
    expect(page.get_by_role("heading", name="Zmieniona – Wisła")).to_be_visible()
    assert vue_server.match_level(match_id) == "Liga Dawna"

    page.goto(f"/matches/{match_id}/edit")
    choose(page, "Liga", "Liga Aktywna")
    page.get_by_role("button", name="Zapisz mecz").click()
    expect(page).to_have_url(re.compile(rf"/matches/{match_id}$"))
    assert vue_server.match_level(match_id) == "Liga Aktywna"
    page.goto(f"/matches/{match_id}/edit")
    page.get_by_label("Liga", exact=True).click()
    assert [o for o in page.get_by_role("option").all_inner_texts() if "nieaktywna" in o] == []


def test_crew_referee_uploads_a_pdf_and_a_photo_then_deletes_one(vue_ui, vue_server):
    match_id = vue_server.make_match()  # CC = Roman Sędzia (account)
    page = vue_ui.page("referee")
    page.goto(f"/matches/{match_id}")
    card = page.locator("#protokol")
    expect(card).to_contain_text("Brak załączników.")
    assert "image/heic" in page.locator("#protokol input[type=file]").get_attribute("accept")

    page.locator("#protokol input[type=file]").set_input_files([
        {"name": "protokol.pdf", "mimeType": "application/pdf", "buffer": PDF_TINY},
        {"name": "zdjecie.png", "mimeType": "image/png", "buffer": PNG_1X1}])
    card.get_by_role("button", name="Dodaj pliki").click()
    items = card.locator(".q-list .q-item")
    expect(items).to_have_count(2)
    expect(items.nth(0)).to_contain_text("protokol.pdf")
    expect(items.nth(1)).to_contain_text("zdjecie.png")

    pdf_href = items.nth(0).get_by_role("link", name="Podgląd").get_attribute("href")
    response = page.request.get(pdf_href)
    assert response.headers["content-type"] == "application/pdf"
    assert response.headers["x-content-type-options"] == "nosniff"
    with page.expect_download() as download:
        items.nth(1).get_by_role("link", name="Pobierz").click()
    assert download.value.suggested_filename == "zdjecie.png"

    items.nth(0).get_by_role("button", name="Usuń plik").click()
    page.get_by_role("dialog").get_by_role("button", name="Anuluj").click()
    expect(items).to_have_count(2)
    items.nth(0).get_by_role("button", name="Usuń plik").click()
    page.get_by_role("dialog").get_by_role("button", name="Usuń plik").click()
    expect(items).to_have_count(1)
    expect(items.first).to_contain_text("zdjecie.png")
    assert [s.original_filename for s in vue_server.scoresheets_of(match_id)] == ["zdjecie.png"]


def test_a_wrong_file_is_refused_with_a_message_and_an_outsider_cannot_upload(vue_ui, vue_server):
    match_id = vue_server.make_match()
    vue_ui.allow(r"status of 415")
    page = vue_ui.page("coach")
    page.goto(f"/matches/{match_id}")
    page.locator("#protokol input[type=file]").set_input_files(
        [{"name": "protokol.pdf", "mimeType": "application/pdf", "buffer": b"<html><script>1</script></html>"}])
    page.locator("#protokol").get_by_role("button", name="Dodaj pliki").click()
    expect(page.get_by_role("alert")).to_contain_text("niedozwolony typ pliku")
    assert not vue_server.scoresheets_of(match_id)

    outsider = vue_ui.page("outsider")
    outsider.goto(f"/matches/{match_id}")
    expect(outsider.locator("#protokol")).to_contain_text("Brak załączników.")
    expect(outsider.locator("#protokol input[type=file]")).to_have_count(0)


def test_matches_list_marks_a_match_with_a_scoresheet(vue_ui, vue_server):
    match_id = vue_server.make_match(team_a="Znacznik", team_b="Protokołowy")
    vue_server.make_match(team_a="Bezznacznikowy", team_b="Mecz")
    vue_server.add_scoresheet(match_id, "p.pdf", PDF_TINY, "application/pdf")
    page = vue_ui.page("referee")
    page.goto("/matches")
    expect(page.locator(".match-row", has_text="Protokołowy").get_by_label("Protokół")).to_be_visible()
    expect(page.locator(".match-row", has_text="Bezznacznikowy")).to_be_visible()
    expect(page.locator(".match-row", has_text="Bezznacznikowy").get_by_label("Protokół")).to_have_count(0)


def test_an_unknown_address_gets_a_not_found_page_with_the_way_back(vue_ui):
    vue_ui.allow(r"status of 404")
    page = vue_ui.page("coach")
    page.goto("/groups/1/coachs")  # not a page of the app: the server answers (with its own error page for now)
    expect(page.get_by_role("heading", name=re.compile(r"^Nie znaleziono"))).to_be_visible()
    page.get_by_role("link", name=re.compile(r"Lista meczów|Wróć do meczów|Wróć do aplikacji")).click()
    expect(page).to_have_url(re.compile(r"/matches$"))


def test_the_apps_own_not_found_page_keeps_the_layout(vue_ui):
    page = vue_ui.page("coach")
    page.goto("/matches")
    expect(page.locator(".match-row").first).to_be_visible()
    page.evaluate("document.querySelector('#app').__vue_app__.config.globalProperties.$router.push('/zupelnie/nieznane')")
    expect(page.get_by_role("heading", name="Nie znaleziono strony")).to_be_visible()
    expect(page.locator(".header-name")).to_have_text("Cezary Trener")
    page.get_by_role("link", name="Wróć do meczów").click()
    expect(page).to_have_url(re.compile(r"/matches$"))


def test_a_missing_match_and_clip_say_so_instead_of_staying_empty(vue_ui):
    vue_ui.allow(r"status of 404")
    page = vue_ui.page("coach")
    page.goto("/matches/999999")
    expect(page.get_by_role("alert")).to_contain_text("Nie ma takiego meczu")
    expect(page.get_by_role("link", name="Mecze").first).to_be_visible()  # the way back stays
    page.goto("/clips/999999")
    expect(page.get_by_role("alert")).to_contain_text("Nie ma takiego klipu")


def test_forbidden_pages_answer_with_the_servers_message(vue_ui, vue_server):
    vue_ui.allow(r"status of 403")
    page = vue_ui.page("referee")
    page.goto("/admin/users")
    expect(page.get_by_role("alert")).to_be_visible()
    expect(page.get_by_role("tab", name="Użytkownicy")).to_have_count(0)

    match_id = vue_server.make_match()  # the referee is not the author, but is in the crew: may not edit
    page.goto(f"/matches/{match_id}/edit")
    expect(page.get_by_role("alert")).to_be_visible()
    expect(page.get_by_label("Nazwa drużyny")).to_have_count(0)


def test_more_than_ten_protocol_files_are_refused_before_sending(vue_ui, vue_server):
    match_id = vue_server.make_match()
    page = vue_ui.page("admin")
    page.goto(f"/matches/{match_id}")
    card = page.locator("#protokol")
    card.locator("input[type=file]").set_input_files(
        [{"name": f"s{i:02d}.png", "mimeType": "image/png", "buffer": PNG_1X1} for i in range(11)])
    expect(page.get_by_role("alert")).to_contain_text("Sprawdź typ, rozmiar i liczbę plików")
    expect(card.locator(".q-chip")).to_have_count(10)  # the eleventh is refused in the browser
    with page.expect_response(lambda r: r.url.endswith(f"/matches/{match_id}/scoresheets")):
        card.get_by_role("button", name="Dodaj pliki").click()
    expect(card.locator(".q-list .q-item")).to_have_count(10)
    assert [s.original_filename for s in vue_server.scoresheets_of(match_id)] == [f"s{i:02d}.png" for i in range(10)]
    expect(card.get_by_role("button", name="Dodaj pliki")).to_have_count(0)  # the limit is reached: no form any more

    other_id = vue_server.make_match()
    for i in range(9):
        vue_server.add_scoresheet(other_id, f"p{i}.png", PNG_1X1, "image/png")
    page.goto(f"/matches/{other_id}")  # nine are stored: only one more fits
    expect(page.locator("#protokol .q-list .q-item")).to_have_count(9)
    page.locator("#protokol input[type=file]").set_input_files(
        [{"name": f"n{i}.png", "mimeType": "image/png", "buffer": PNG_1X1} for i in range(2)])
    expect(page.get_by_role("alert")).to_contain_text("liczbę plików")
    expect(page.locator("#protokol .q-chip")).to_have_count(1)
    assert len(vue_server.scoresheets_of(other_id)) == 9
