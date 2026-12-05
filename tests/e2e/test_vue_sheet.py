"""The assessment sheet and the self-assessment on the Vue host: the coach-to-referee flow, the guard against losing
typed text, and printing."""
import re

from playwright.sync_api import expect

TYPED = "Pewne ustawienie.\nDobra rotacja."


def column(page, label):
    return page.locator(".sheet-columns > .q-card").filter(has_text=label)


def closing_is_blocked(page) -> bool:
    return page.evaluate("(() => { const e = new Event('beforeunload', { cancelable: true }); window.dispatchEvent(e); return e.defaultPrevented })()")


def leave_dialog(page):
    return page.get_by_role("dialog").filter(has_text="Niezapisane zmiany")


def test_coach_fills_in_and_publishes_and_a_crew_referee_reads(vue_ui, vue_server):
    match_id = vue_server.make_match()  # CC = Roman Sędzia (account), U1 = Kasia Żółć (typed)
    vue_ui.allow(r"status of 40[4]")
    vue_ui.allow(r"status of 422")
    coach = vue_ui.page("coach")
    coach.goto(f"/matches/{match_id}")
    coach.get_by_role("button", name="Wypełnij arkusz").click()
    expect(coach).to_have_url(re.compile(r"/sheets/(\d+)/edit$"))
    sheet_url = coach.url.removesuffix("/edit")
    expect(coach.get_by_role("heading", name="Arkusz oceny sędziów")).to_be_visible()
    mechanics = column(coach, "CC · Roman Sędzia").get_by_label("Mechanika")
    mechanics.fill(TYPED)
    coach.get_by_label("Wynik").fill("78:65")

    # leaving with unsaved text asks first and staying keeps the text
    coach.get_by_role("link", name="Podgląd").click()
    expect(leave_dialog(coach)).to_be_visible()
    leave_dialog(coach).get_by_role("button", name="Zostań").click()
    expect(leave_dialog(coach)).to_have_count(0)
    expect(coach).to_have_url(re.compile(r"/edit$"))
    expect(mechanics).to_have_value(TYPED)

    # closing or reloading the tab asks as well
    assert closing_is_blocked(coach)

    # saving disarms the guard, so the preview opens without asking
    coach.get_by_role("button", name="Zapisz szkic").click()
    expect(coach.get_by_role("status").filter(has_text="Zapisano szkic")).to_be_visible()
    assert not closing_is_blocked(coach)
    coach.get_by_role("link", name="Podgląd").click()
    expect(coach).to_have_url(re.compile(r"/sheets/\d+$"))
    expect(leave_dialog(coach)).to_have_count(0)
    expect(coach.locator(".sheet-entries").first).to_contain_text("Pewne ustawienie.")
    coach.get_by_role("link", name="Edytuj arkusz").click()
    expect(mechanics).to_have_value(TYPED)

    # a draft is private to its author
    referee = vue_ui.page("referee")
    referee.goto(sheet_url)
    expect(referee.get_by_role("alert")).to_be_visible()
    referee.goto(f"/matches/{match_id}")
    expect(referee.get_by_role("heading", name="Arkusze oceny")).to_have_count(0)

    coach.get_by_role("button", name="Opublikuj").click()
    expect(leave_dialog(coach)).to_have_count(0)
    expect(coach.get_by_role("alert")).to_contain_text("stopień trudności")  # nothing to confirm yet, the server refuses
    coach.get_by_label("Stopień trudności").click()
    coach.get_by_role("option", name="trudny").click()
    coach.get_by_role("button", name="Opublikuj").click()
    publish = coach.get_by_role("dialog").filter(has_text="Opublikować arkusz?")
    expect(publish).to_contain_text("Puste pola: 24 z 25")
    publish.get_by_role("button", name="Anuluj").click()
    expect(publish).to_have_count(0)
    expect(coach).to_have_url(re.compile(r"/edit$"))
    coach.get_by_role("button", name="Opublikuj").click()
    coach.get_by_role("dialog").get_by_role("button", name="Opublikuj").click()
    expect(coach.get_by_role("status").filter(has_text="Opublikowano arkusz")).to_be_visible()
    expect(coach).to_have_url(re.compile(r"/sheets/\d+$"))
    expect(coach.locator(".sheet-entries").first).to_contain_text("Pewne ustawienie.")

    referee.goto(f"/matches/{match_id}")
    expect(referee.get_by_role("heading", name="Arkusze oceny")).to_be_visible()
    referee.get_by_role("link", name=re.compile("Cezary Trener")).click()
    expect(referee.locator(".sheet-entries").first).to_contain_text("Pewne ustawienie.")
    expect(referee.get_by_role("link", name="Edytuj arkusz")).to_have_count(0)
    outsider = vue_ui.page("outsider")
    outsider.goto(f"/matches/{match_id}")
    expect(outsider.get_by_role("heading", name="Arkusze oceny")).to_have_count(0)
    outsider.goto(sheet_url)
    expect(outsider.get_by_role("alert")).to_be_visible()


def test_sheet_for_print_without_navigation_and_buttons(vue_ui, vue_server):
    match_id = vue_server.make_match()
    page = vue_ui.page("coach")
    page.goto(f"/matches/{match_id}")
    page.get_by_role("button", name="Wypełnij arkusz").click()
    page.get_by_label("Wynik").fill("70:60")
    page.get_by_label("Stopień trudności").click()
    page.get_by_role("option", name="normalny").click()
    page.get_by_role("button", name="Opublikuj").click()
    page.get_by_role("dialog").get_by_role("button", name="Opublikuj").click()
    expect(page.get_by_role("status").filter(has_text="Opublikowano arkusz")).to_be_visible()
    print_button = page.get_by_role("button", name="Drukuj / zapisz jako PDF")
    expect(print_button).to_be_visible()
    expect(page.locator(".q-header")).to_be_visible()
    expect(page.locator(".q-drawer")).to_be_visible()
    page.emulate_media(media="print")
    for hidden in (".q-header", ".q-drawer", ".print-hide"):
        expect(page.locator(hidden).first).to_be_hidden()
    expect(print_button).to_be_hidden()
    expect(page.get_by_role("heading", name="Arkusz oceny sędziów")).to_be_visible()
    expect(page.locator(".sheet-columns")).to_be_visible()


def test_a_self_assessment_draft_is_guarded_until_saved(vue_ui, vue_server):
    match_id = vue_server.make_match()
    page = vue_ui.page("referee")
    page.goto(f"/matches/{match_id}")
    page.get_by_role("button", name="Wypełnij samoocenę").click()
    expect(page).to_have_url(re.compile(r"/self-assessments/\d+/edit$"))
    answer = page.get_by_label(re.compile("Co uważam o swoim sędziowaniu"))
    answer.fill("Spokojny mecz.")

    page.get_by_role("link", name="Podgląd").click()  # the preview must not lose the typed text
    expect(leave_dialog(page)).to_be_visible()
    leave_dialog(page).get_by_role("button", name="Zostań").click()
    expect(answer).to_have_value("Spokojny mecz.")

    page.get_by_role("button", name="Zapisz szkic").click()
    expect(page.get_by_role("status").filter(has_text="Zapisano szkic")).to_be_visible()
    page.get_by_role("link", name="Podgląd").click()
    expect(leave_dialog(page)).to_have_count(0)
    expect(page.get_by_text("Spokojny mecz.")).to_be_visible()


def test_match_form_asks_before_discarding_changes(vue_ui, vue_server):
    page = vue_ui.page("admin")
    page.goto("/matches/new")
    page.get_by_label("Nazwa drużyny").first.fill("Legia")
    page.get_by_role("link", name="Anuluj").click()
    expect(leave_dialog(page)).to_be_visible()
    leave_dialog(page).get_by_role("button", name="Wyjdź bez zapisywania").click()
    expect(page).to_have_url(re.compile(r"/matches$"))
    page.goto("/matches/new")
    page.get_by_role("link", name="Anuluj").click()  # untouched form, nothing to lose
    expect(page).to_have_url(re.compile(r"/matches$"))
    expect(leave_dialog(page)).to_have_count(0)


def test_clip_description_form_asks_before_discarding_changes(vue_ui, vue_server):
    match_id = vue_server.make_match()
    video_id = vue_server.make_ready_video(match_id)
    for period, at in (("Q1", 5.0), ("Q2", 15.0), ("Q3", 25.0), ("Q4", 35.0)):
        vue_server.set_mark(video_id, period, at)
    clip_id = vue_server.insert_clip(video_id, 20.0, official="CC", category="kroki", described=True, file=True,
                                     description="Stary opis")
    page = vue_ui.page("coach")
    page.goto(f"/clips/{clip_id}")
    page.get_by_role("button", name="Edytuj opis").click()
    page.get_by_role("textbox", name="Opis", exact=True).fill("Nowy opis")
    page.get_by_role("link", name="Wróć do meczu").first.click()
    expect(leave_dialog(page)).to_be_visible()
    leave_dialog(page).get_by_role("button", name="Zostań").click()
    expect(page.get_by_role("textbox", name="Opis", exact=True)).to_have_value("Nowy opis")
    page.get_by_role("button", name="Zapisz opis").click()
    expect(page.get_by_role("button", name="Zapisz opis")).to_have_count(0)
    page.get_by_role("link", name="Wróć do meczu").first.click()
    expect(page).to_have_url(re.compile(rf"/matches/{match_id}$"))
    expect(leave_dialog(page)).to_have_count(0)
