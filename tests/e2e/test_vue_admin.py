"""The admin tabs "Dziennik", "Trwające" and the upload rejections on the Vue host."""
import re

from playwright.sync_api import expect


def choose(page, label: str, option: str) -> None:
    page.get_by_label(label, exact=True).click()
    page.get_by_role("option", name=option, exact=True).click()


def test_the_audit_log_filters_and_pages(vue_ui, vue_server):
    vue_server.add_audit_events("Wpis dziennika A", 3)
    vue_server.add_audit_events("Wpis dziennika B", 60, action="e2e.paging")
    vue_server.add_audit_events("Błąd dziennika C", 1, status=500, action="e2e.error")
    page = vue_ui.page("admin")
    page.goto("/admin")
    expect(page).to_have_url(re.compile(r"/admin/users$"))
    expect(page.get_by_role("tab", name="Dziennik")).to_be_visible()
    expect(page.get_by_role("tab", name="Trwające")).to_be_visible()
    expect(page.get_by_role("tab", name="Tagi")).to_be_visible()
    page.get_by_role("tab", name="Dziennik").click()
    expect(page).to_have_url(re.compile(r"/admin/audit$"))
    expect(page.get_by_role("heading", name="Dziennik aktywności")).to_be_visible()
    entries = page.get_by_role("list", name="Wpisy dziennika").locator(".audit-entry")
    expect(entries).to_have_count(50)
    expect(page.get_by_role("navigation").filter(has=page.get_by_role("button", name="2"))).to_be_visible()
    page.get_by_role("button", name="2", exact=True).click()
    expect(page).to_have_url(re.compile(r"page=2"))
    expect(entries.first).to_be_visible()

    page.get_by_label("Tylko błędy (kod 400 i wyższy)").check()
    page.get_by_role("button", name="Filtruj").click()
    expect(page).to_have_url(re.compile(r"errors=1"))
    expect(entries.filter(has_text="Błąd dziennika C")).to_have_count(1)
    expect(entries.filter(has_text="Wpis dziennika A")).to_have_count(0)
    expect(entries.filter(has_text="Kod 500")).to_have_count(1)

    page.get_by_role("link", name="Wyczyść").click()
    choose(page, "Operacja", "e2e.error")
    page.get_by_role("button", name="Filtruj").click()
    expect(entries).to_have_count(1)
    choose(page, "Okres", "ostatnie 24 h")
    page.get_by_role("button", name="Filtruj").click()
    expect(page).to_have_url(re.compile(r"period=24h"))
    expect(entries).to_have_count(1)
    expect(page.get_by_label("Od", exact=True)).to_be_disabled()  # a period replaces the date range
    page.get_by_role("link", name="Wyczyść").click()
    page.get_by_label("Od", exact=True).fill("2000-01-01")
    page.get_by_label("Do", exact=True).fill("2000-01-02")
    page.get_by_role("button", name="Filtruj").click()
    expect(page.get_by_text("Brak wpisów dla tych filtrów.")).to_be_visible()


def test_live_activity_polls_and_cancels_an_upload(vue_ui, vue_server):
    match_id = vue_server.make_match()
    first = vue_server.add_upload("coach", match_id=match_id, filename="pierwszy.mp4", offset=2500)
    page = vue_ui.page("admin")
    page.goto("/admin/activity")
    expect(page.get_by_role("heading", name="Trwające", exact=True)).to_be_visible()
    expect(page.get_by_text("Wolne miejsce")).to_be_visible()
    expect(page.get_by_text(re.compile("Worker \\(konwersje"))).to_be_visible()
    uploads = page.get_by_role("list", name="Wgrywane pliki").locator(".q-item")
    expect(uploads).to_have_count(1)
    expect(uploads).to_contain_text("pierwszy.mp4")
    expect(uploads).to_contain_text("25%")
    expect(uploads).to_contain_text("aktywny")
    expect(page.get_by_text("Kolejka konwersji jest pusta.")).to_be_visible()
    expect(page.get_by_text("Brak błędów konwersji.")).to_be_visible()

    second = vue_server.add_upload("referee", filename="drugi.mp4", offset=100, silent_minutes=90)  # created later
    expect(uploads).to_have_count(2, timeout=15_000)  # picked up by the 5 s polling, no reload
    expect(uploads.filter(has_text="drugi.mp4")).to_contain_text("bezczynny")

    page.get_by_role("button", name="Anuluj wgrywanie pliku drugi.mp4").click()
    page.get_by_role("dialog").get_by_role("button", name="Przerwij wgrywanie").click()
    expect(page.get_by_role("status").filter(has_text="Przerwano wgrywanie pliku „drugi.mp4”")).to_be_visible()
    expect(uploads).to_have_count(1)
    assert not vue_server.upload_exists(second) and vue_server.upload_exists(first)
    page.get_by_role("button", name="Anuluj wgrywanie pliku pierwszy.mp4").click()
    page.get_by_role("dialog").get_by_role("button", name="Anuluj").click()  # leaving the dialog keeps the upload
    expect(page.get_by_role("dialog")).to_have_count(0)
    assert vue_server.upload_exists(first)

    page.get_by_role("button", name="Anuluj wgrywanie pliku pierwszy.mp4").click()
    page.get_by_role("dialog").get_by_role("button", name="Przerwij wgrywanie").click()
    expect(page.get_by_text("Nic się teraz nie wgrywa.")).to_be_visible()
    assert not vue_server.upload_exists(first)


def test_only_admins_see_the_log_tabs(vue_ui):
    coach = vue_ui.page("coach")
    coach.goto("/admin")
    expect(coach.get_by_role("tab", name="Tagi")).to_be_visible()
    expect(coach.get_by_role("tab", name="Dziennik")).to_have_count(0)
    expect(coach.get_by_role("tab", name="Trwające")).to_have_count(0)
    vue_ui.allow("status of 403")
    coach.goto("/admin/audit")
    expect(coach.get_by_role("alert")).to_be_visible()


def test_upload_rejections_are_deleted_one_by_one_and_all_at_once(vue_ui, vue_server):
    vue_server.add_rejections(3)
    page = vue_ui.page("admin")
    page.goto("/admin/users")
    warning = page.get_by_role("alert").filter(has_text="Brak miejsca na dysku:")
    expect(warning).to_contain_text("(3)")
    warning.get_by_role("link", name="Zobacz szczegóły i zwolnij miejsce").click()
    expect(page).to_have_url(re.compile(r"/admin/retention$"))
    rows = page.get_by_role("list", name="Odrzucone uploady").locator(".rejection-row")
    expect(rows).to_have_count(3)
    expect(rows.first).to_contain_text("2,79 GB")
    rows.first.get_by_role("button", name=re.compile("Usuń wpis")).click()
    expect(page.get_by_role("status").filter(has_text="Usunięto wpis o odrzuconym uploadzie.")).to_be_visible()
    expect(rows).to_have_count(2)
    assert vue_server.rejection_count() == 2
    page.get_by_role("button", name="Wyczyść wszystkie").click()
    page.get_by_role("dialog").get_by_role("button", name="Anuluj").click()
    expect(page.get_by_role("dialog")).to_have_count(0)
    assert vue_server.rejection_count() == 2
    page.get_by_role("button", name="Wyczyść wszystkie").click()
    page.get_by_role("dialog").get_by_role("button", name="Wyczyść wszystkie").click()
    expect(page.get_by_role("status").filter(has_text="Wyczyszczono listę odrzuconych uploadów (2).")).to_be_visible()
    expect(page.get_by_role("list", name="Odrzucone uploady")).to_have_count(0)
    assert vue_server.rejection_count() == 0
    page.goto("/admin/users")
    expect(page.get_by_role("alert").filter(has_text="Brak miejsca na dysku:")).to_have_count(0)
