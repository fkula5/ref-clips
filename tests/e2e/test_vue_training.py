"""Training groups and sets on the Vue host: membership, the hidden referee names (CC/U1/U2), the coach note, editing
and deleting (ported from test_groups.py and test_sets.py).
"""
import re
import shutil

from playwright.sync_api import expect


def choose(page, label: str, option: str) -> None:
    page.get_by_label(label, exact=True).click()
    page.get_by_role("option", name=option, exact=True).click()


def playable(server, clip_id: int) -> None:
    shutil.copy(server.sample, server.data_dir / server.clip(clip_id).clip_path)


def test_coach_builds_a_group_and_the_referee_sees_it_and_the_notification(vue_ui, vue_server):
    in_group = vue_server.make_match(team_a="Grupowi", team_b="Goście")
    outside = vue_server.make_match(team_a="Obcy", team_b="Goście", officials=(("CC", "outsider"), ("U1", "Jan Obcy")))
    clip_in = vue_server.insert_clip(vue_server.make_ready_video(in_group), 18.0, author="referee", described=True,
                                     description="Klip grupowy")
    clip_out = vue_server.insert_clip(vue_server.make_ready_video(outside), 18.0, described=True,
                                      description="Klip spoza grupy")

    referee = vue_ui.page("referee")
    referee.goto("/groups")
    expect(referee.get_by_role("heading", name="Grupy szkoleniowe")).to_be_visible()
    expect(referee.get_by_role("button", name="Dodaj grupę")).to_have_count(0)

    coach = vue_ui.page("coach")
    coach.goto("/groups")
    coach.get_by_role("button", name="Dodaj grupę").click()
    coach.get_by_label("Nazwa").fill("Grupa E2E")
    coach.get_by_label("Opis").fill("Sędziowie na sezon")
    coach.get_by_role("button", name="Utwórz grupę").click()
    expect(coach.get_by_role("heading", name="Grupa E2E", exact=True)).to_be_visible()
    expect(coach).to_have_url(re.compile(r"/groups/\d+$"))
    group_url = coach.url

    choose(coach, "Sędzia", "Roman Sędzia")
    coach.get_by_role("button", name="Dodaj sędziego").click()
    member = coach.get_by_role("listitem").filter(has_text="Roman Sędzia")
    expect(member).to_have_count(1)
    expect(member).to_contain_text(re.compile(r"Znaczniki [1-9]"))  # the server is shared: other tests add markers too
    expect(member).to_contain_text("Ostatnia aktywność")

    choose(coach, "Okres (dni)", "7")
    expect(coach).to_have_url(re.compile(r"days=7"))
    expect(coach.get_by_role("listitem").filter(has_text="Roman Sędzia")).to_contain_text(re.compile(r"Znaczniki [1-9]"))

    coach.goto("/clips")
    expect(coach.locator(".clip-result").first).to_be_visible()  # the filter options arrive with the list
    choose(coach, "Grupa szkoleniowa", "Grupa E2E")
    coach.get_by_role("button", name="Filtruj").click()
    expect(coach).to_have_url(re.compile(r"group=\d+"))
    expect(coach.locator(".clip-result").filter(has_text="Klip grupowy")).to_have_count(1)
    expect(coach.locator(".clip-result").filter(has_text="Klip spoza grupy")).to_have_count(0)
    assert clip_out

    referee.goto("/notifications")
    item = referee.locator(".q-item").filter(has_text="Grupa E2E")
    expect(item).to_have_count(1)
    expect(item).to_contain_text("Cezary Trener")
    item.get_by_role("button", name="Otwórz").click()
    expect(referee).to_have_url(re.compile(r"/groups$"))
    card = referee.locator(".q-card").filter(has_text="Grupa E2E")
    expect(card).to_contain_text("Sędziowie na sezon")
    expect(card.get_by_role("link", name="Otwórz grupę")).to_have_count(0)  # a referee sees the group, not its page
    assert clip_in

    coach.goto(group_url)
    coach.get_by_role("listitem").filter(has_text="Roman Sędzia").get_by_role("button", name="Usuń z grupy").click()
    coach.get_by_role("dialog").get_by_role("button", name="Usuń").click()
    expect(coach.get_by_role("listitem").filter(has_text="Roman Sędzia")).to_have_count(0)
    expect(coach.get_by_text("Brak sędziów w grupie.")).to_be_visible()


def test_coaches_of_a_group_are_added_removed_and_the_last_one_stays(vue_ui):
    vue_ui.allow("status of 422")
    coach = vue_ui.page("coach")
    coach.goto("/groups")
    coach.get_by_role("button", name="Dodaj grupę").click()
    coach.get_by_label("Nazwa").fill("Grupa dwóch trenerów")
    coach.get_by_role("button", name="Utwórz grupę").click()
    expect(coach.get_by_role("heading", name="Grupa dwóch trenerów", exact=True)).to_be_visible()

    choose(coach, "Szkoleniowiec", "Daria Trenerka")
    coach.get_by_role("button", name="Dodaj szkoleniowca").click()
    coaches = coach.locator("section, .q-card__section").filter(has=coach.get_by_role("heading", name="Szkoleniowcy"))
    expect(coaches.get_by_role("listitem").filter(has_text="Daria Trenerka")).to_have_count(1)

    second = vue_ui.page("coach2")
    second.goto(coach.url)
    expect(second.get_by_role("heading", name="Grupa dwóch trenerów", exact=True)).to_be_visible()

    coaches.get_by_role("listitem").filter(has_text="Daria Trenerka").get_by_role("button", name="Usuń z grupy").click()
    coach.get_by_role("dialog").get_by_role("button", name="Usuń").click()
    expect(coaches.get_by_role("listitem").filter(has_text="Daria Trenerka")).to_have_count(0)

    coaches.get_by_role("listitem").filter(has_text="Cezary Trener").get_by_role("button", name="Usuń z grupy").click()
    coach.get_by_role("dialog").get_by_role("button", name="Usuń").click()
    expect(coach.get_by_role("alert").filter(has_text="musi zostać co najmniej jeden szkoleniowiec")).to_be_visible()
    expect(coaches.get_by_role("listitem").filter(has_text="Cezary Trener")).to_have_count(1)


def test_a_group_is_edited_and_deleted(vue_ui):
    coach = vue_ui.page("coach")
    coach.goto("/groups")
    coach.get_by_role("button", name="Dodaj grupę").click()
    coach.get_by_label("Nazwa").fill("Do skasowania")
    coach.get_by_role("button", name="Utwórz grupę").click()
    expect(coach.get_by_role("heading", name="Do skasowania", exact=True)).to_be_visible()
    coach.get_by_role("button", name="Edytuj grupę").click()
    coach.get_by_label("Nazwa").fill("Po zmianie")
    coach.get_by_label("Opis").fill("Nowy opis")
    coach.get_by_role("button", name="Zapisz grupę").click()
    expect(coach.get_by_role("heading", name="Po zmianie", exact=True)).to_be_visible()
    expect(coach.get_by_text("Nowy opis")).to_be_visible()

    coach.get_by_role("button", name="Usuń grupę").click()
    coach.get_by_role("dialog").get_by_role("button", name="Anuluj").click()
    expect(coach.get_by_role("heading", name="Po zmianie", exact=True)).to_be_visible()
    coach.get_by_role("button", name="Usuń grupę").click()
    coach.get_by_role("dialog").get_by_role("button", name="Usuń").click()
    expect(coach).to_have_url(re.compile(r"/groups$"))
    expect(coach.locator(".q-card").filter(has_text="Po zmianie")).to_have_count(0)


def test_coach_builds_a_set_from_the_clip_page_and_a_referee_views_it_with_names_hidden(vue_ui, vue_server):
    match_id = vue_server.make_match(officials=(("CC", "Jan Tajemniczy"), ("U1", "Kasia Żółć")),
                                     team_a="Zestawowi", team_b="Goście")
    video_id = vue_server.make_ready_video(match_id)
    first = vue_server.insert_clip(video_id, 18.0, official="CC", category="kroki", description="Opis z meczu",
                                   described=True, file=True)
    second = vue_server.insert_clip(video_id, 30.0, official="U1", category="aut", described=True, file=True)
    for clip_id in (first, second):  # a real playable file, without cutting it with ffmpeg
        playable(vue_server, clip_id)

    coach = vue_ui.page("coach")
    coach.goto(f"/clips/{first}")
    coach.get_by_label("Nazwa nowego zestawu").fill("Akcja rzutowa E2E")
    coach.get_by_role("button", name="Dodaj do zestawu").click()
    expect(coach.get_by_role("link", name="Akcja rzutowa E2E")).to_be_visible()
    coach.goto(f"/clips/{second}")
    choose(coach, "Istniejący zestaw", "Akcja rzutowa E2E")
    coach.get_by_role("button", name="Dodaj do zestawu").click()
    expect(coach.get_by_role("link", name="Akcja rzutowa E2E")).to_be_visible()

    coach.goto("/training-sets")
    coach.get_by_role("link", name=re.compile("Akcja rzutowa E2E")).click()
    expect(coach.get_by_role("heading", name="Akcja rzutowa E2E", exact=True)).to_be_visible()
    expect(coach.get_by_role("heading", name="Klipy (2)")).to_be_visible()
    set_url = coach.url
    coach.get_by_role("link", name="Oglądaj").first.click()
    coach.get_by_label("Notatka", exact=True).fill("Zwróć uwagę na kroki rozbiegowe")
    with coach.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/note")) as saved:
        coach.get_by_role("button", name="Zapisz notatkę").click()
    assert saved.value.ok
    coach.reload()
    expect(coach.get_by_label("Notatka", exact=True)).to_have_value("Zwróć uwagę na kroki rozbiegowe")
    viewer_url = coach.url

    referee = vue_ui.page("referee")
    referee.goto(viewer_url)
    expect(referee.get_by_text("Klip 1 z 2")).to_be_visible()
    main = referee.locator("main.q-page")
    for text in ("CC", "Zwróć uwagę na kroki rozbiegowe", "Opis z meczu", "kroki"):
        expect(main).to_contain_text(text)
    expect(main).not_to_contain_text("Tajemniczy")
    expect(main).not_to_contain_text("Jan")
    expect(referee.get_by_role("button", name="Zapisz notatkę")).to_have_count(0)
    referee.wait_for_function("() => document.querySelector('video')?.readyState >= 1")

    referee.get_by_role("link", name="Następny klip").click()
    expect(referee.get_by_text("Klip 2 z 2")).to_be_visible()
    expect(referee.get_by_text("U1")).to_be_visible()
    expect(referee.locator("main.q-page")).not_to_contain_text("Żółć")
    with referee.expect_download() as download:
        referee.get_by_role("link", name="Pobierz MP4").click()
    assert download.value.suggested_filename == "II-liga_U1_aut.mp4"
    referee.get_by_role("link", name="Szczegóły klipu").click()
    expect(referee).to_have_url(re.compile(rf"/clips/{second}$"))
    expect(referee.locator(".clip-facts")).to_contain_text("Kasia Żółć")  # the clip page itself is not hidden

    coach.goto(set_url)  # a coach turns the names on
    coach.get_by_role("button", name="Edytuj zestaw").click()
    coach.get_by_label("Pokazuj nazwiska sędziów w zestawie").check()
    coach.get_by_role("button", name="Zapisz zestaw").click()
    referee.goto(viewer_url)
    expect(referee.locator("main.q-page")).to_contain_text("Jan Tajemniczy")


def test_a_set_is_edited_reordered_pinned_to_a_group_and_deleted(vue_ui, vue_server):
    match_id = vue_server.make_match(team_a="Kolejność", team_b="Goście")
    video_id = vue_server.make_ready_video(match_id)
    a = vue_server.insert_clip(video_id, 10.0, official="CC", category="kroki", described=True, file=True)
    b = vue_server.insert_clip(video_id, 20.0, official="U1", category="aut", described=True, file=True)
    playable(vue_server, a)
    playable(vue_server, b)
    coach = vue_ui.page("coach")
    for clip_id in (a, b):
        coach.goto(f"/clips/{clip_id}")
        if clip_id == a:
            coach.get_by_label("Nazwa nowego zestawu").fill("Zestaw do zmian")
        else:
            choose(coach, "Istniejący zestaw", "Zestaw do zmian")
        coach.get_by_role("button", name="Dodaj do zestawu").click()
        expect(coach.get_by_role("link", name="Otwórz zapisany zestaw")).to_be_visible()
    coach.get_by_role("link", name="Otwórz zapisany zestaw").click()
    expect(coach.get_by_role("heading", name="Klipy (2)")).to_be_visible()
    rows = coach.locator(".q-item").filter(has=coach.get_by_role("link", name="Oglądaj"))
    expect(rows.nth(0)).to_contain_text("kroki")
    rows.nth(1).get_by_role("button", name="Przesuń w górę").click()
    expect(rows.nth(0)).to_contain_text("aut")
    expect(rows.nth(1)).to_contain_text("kroki")

    coach.get_by_role("button", name="Edytuj zestaw").click()
    coach.get_by_label("Nazwa").fill("Zestaw po zmianach")
    coach.get_by_label("Opis").fill("Opis zestawu")
    coach.get_by_role("button", name="Zapisz zestaw").click()
    expect(coach.get_by_role("heading", name="Zestaw po zmianach", exact=True)).to_be_visible()

    rows.nth(0).get_by_role("button", name="Usuń z zestawu").click()
    coach.get_by_role("dialog").get_by_role("button", name="Potwierdź").click()
    expect(coach.get_by_role("heading", name="Klipy (1)")).to_be_visible()

    coach.get_by_role("link", name="Grupy szkoleniowe").first.click()
    coach.get_by_role("button", name="Dodaj grupę").click()
    coach.get_by_label("Nazwa").fill("Grupa z zestawem")
    coach.get_by_role("button", name="Utwórz grupę").click()
    expect(coach.get_by_role("heading", name="Grupa z zestawem", exact=True)).to_be_visible()
    group_url = coach.url
    coach.goto("/training-sets")
    coach.get_by_role("link", name=re.compile("Zestaw po zmianach")).click()
    choose(coach, "Grupa szkoleniowa", "Grupa z zestawem")
    coach.get_by_role("button", name="Przypnij").click()
    expect(coach.locator(".q-chip").filter(has_text="Grupa z zestawem")).to_have_count(1)
    coach.goto(group_url)
    expect(coach.locator("a").filter(has_text="Zestaw po zmianach")).to_have_count(1)
    coach.go_back()
    coach.locator(".q-chip").filter(has_text="Grupa z zestawem").locator(".q-chip__icon--remove").click()
    coach.get_by_role("dialog").get_by_role("button", name="Potwierdź").click()
    expect(coach.get_by_text("Zestaw nie jest przypięty do żadnej grupy.")).to_be_visible()

    coach.get_by_role("button", name="Usuń zestaw").click()
    coach.get_by_role("dialog").get_by_role("button", name="Potwierdź").click()
    expect(coach).to_have_url(re.compile(r"/training-sets$"))
    expect(coach.get_by_role("link", name=re.compile("Zestaw po zmianach"))).to_have_count(0)

    referee = vue_ui.page("referee")  # a referee only watches
    referee.goto("/training-sets")
    expect(referee.get_by_role("button", name="Dodaj zestaw")).to_have_count(0)
