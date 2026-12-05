"""The self-assessment of a match outside the system on the Vue host: the entry screen, the manual sheet, sending,
who may read it afterwards and the ZIP rule."""
import re

from playwright.sync_api import expect

from tests.e2e.test_mobile import overflow


def test_a_referee_writes_a_sheet_for_a_match_outside_the_system_and_a_coach_reads_it(vue_ui, vue_server):
    vue_ui.allow(r"status of 40[39]")
    vue_ui.allow(r"status of 422")
    referee = vue_ui.page("referee")
    referee.goto("/self-assessments")
    expect(referee.get_by_role("heading", name="Moje samooceny", level=1)).to_be_visible()
    referee.get_by_role("link", name="Nowa samoocena — mecz spoza systemu").click()
    expect(referee).to_have_url(re.compile(r"/self-assessments/new$"))
    referee.reload()  # looking at the entry screen never starts a draft
    expect(referee.get_by_role("heading", name="Nowa samoocena — mecz spoza systemu")).to_be_visible()
    referee.get_by_role("button", name="Załóż samoocenę").click()
    expect(referee).to_have_url(re.compile(r"/self-assessments/(\d+)/edit$"))
    sa_id = re.search(r"/self-assessments/(\d+)/edit", referee.url).group(1)
    expect(referee.get_by_text("spoza systemu").first).to_be_visible()
    expect(referee.get_by_text("Widoczny tylko dla Ciebie, dopóki go nie wyślesz")).to_be_visible()

    referee.get_by_role("button", name="Wyślij samoocenę").click()  # an empty sheet is refused, the draft stays
    referee.get_by_role("dialog").get_by_role("button", name="Wyślij samoocenę").click()
    expect(referee.get_by_role("alert")).to_be_visible()

    referee.get_by_label("Liga", exact=True).fill("Liga Amatorska")
    referee.get_by_label("Data meczu").fill("2026-11-07")
    referee.get_by_label("Gospodarze").fill("Śląsk")
    referee.get_by_label("Goście").fill("Zagłębie")
    referee.get_by_label("Sędzia główny").fill("Jan Kowalski")
    for _ in range(3):
        referee.get_by_role("button", name="Dodaj wiersz ręcznie").click()
        expect(referee.get_by_role("status").filter(has_text="Zapisano szkic")).to_be_visible()
    names = referee.get_by_label("Nazwa klipu")
    expect(names).to_have_count(3)
    for index in range(3):
        names.nth(index).fill(f"Faul {index + 1}")
        referee.get_by_label("Opis klipu").nth(index).fill(f"Opis sytuacji {index + 1}")
    referee.get_by_label(re.compile("Co uważam o swoim sędziowaniu")).fill("Spokojny mecz.")
    referee.get_by_label(re.compile("Co było dobre")).fill("Współpraca z U1.")
    referee.get_by_label(re.compile("Co było złe")).fill("Ustawienie w kontrataku.")
    referee.get_by_role("button", name="Zapisz szkic").click()
    expect(referee.get_by_role("status").filter(has_text="Zapisano szkic")).to_be_visible()

    coach = vue_ui.page("coach")
    assert coach.request.get(f"/self-assessments/{sa_id}", headers={"Accept": "application/json"}).status == 404  # a draft is private
    referee.get_by_role("link", name="Podgląd").click()
    expect(referee.get_by_role("link", name="Pobierz PDF")).to_be_visible()
    expect(referee.get_by_role("link", name=re.compile("Pobierz ZIP"))).to_have_count(0)  # drafts have no ZIP
    assert referee.request.get(f"/self-assessments/{sa_id}/zip", headers={"Accept": "application/json"}).status == 409
    referee.get_by_role("link", name="Edytuj szkic").click()

    referee.get_by_role("button", name="Wyślij samoocenę").click()
    referee.get_by_role("dialog").get_by_role("button", name="Wyślij samoocenę").click()
    expect(referee).to_have_url(re.compile(rf"/self-assessments/{sa_id}$"))
    expect(referee.get_by_text("Wysłana", exact=False).first).to_be_visible()
    expect(referee.get_by_role("link", name=re.compile("Pobierz ZIP"))).to_be_visible()
    expect(referee.get_by_text("Faul 2")).to_be_visible()
    assert referee.request.get(f"/self-assessments/{sa_id}/pdf").headers["content-type"] == "application/pdf"
    zip_reply = referee.request.get(f"/self-assessments/{sa_id}/zip")
    assert zip_reply.status == 200 and zip_reply.headers["content-type"] == "application/zip"

    coach.goto("/self-assessments")
    expect(coach.get_by_role("heading", name="Samooceny sędziów")).to_be_visible()
    row = coach.get_by_role("list", name="Wysłane samooceny").locator(".q-item").filter(has_text="Liga Amatorska")
    expect(row).to_have_count(1)
    expect(row).to_contain_text("spoza systemu")
    expect(row).to_contain_text("Roman Sędzia")
    expect(coach.get_by_role("link", name="Nowa samoocena — mecz spoza systemu")).to_have_count(0)
    row.click()
    expect(coach).to_have_url(re.compile(rf"/self-assessments/{sa_id}$"))
    expect(coach.get_by_text("Opis sytuacji 3")).to_be_visible()
    expect(coach.get_by_role("button", name="Edytuj szkic")).to_have_count(0)
    coach.goto("/self-assessments/new")  # coaches and admins cannot start one
    expect(coach.get_by_role("alert")).to_be_visible()


def test_the_standalone_sheet_screens_fit_a_phone(vue_ui, vue_server):
    page = vue_ui.page("outsider", mobile=True, viewport={"width": 375, "height": 844})
    page.goto("/self-assessments/new")
    page.get_by_role("button", name="Załóż samoocenę").click()
    expect(page).to_have_url(re.compile(r"/edit$"))
    for _ in range(2):
        page.get_by_role("button", name="Dodaj wiersz ręcznie").click()
        expect(page.get_by_label("Nazwa klipu")).to_have_count(_ + 1)
    for path in (page.url, "/self-assessments"):
        page.goto(path)
        page.wait_for_load_state("networkidle")
        result = overflow(page)
        assert result["scroll"] <= result["client"] and not result["bad"], (path, result)
