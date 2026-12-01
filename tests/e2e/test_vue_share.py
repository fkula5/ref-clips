"""Sharing a whole recording on the Vue host: the match screen, the once-shown link, the public page and revoking."""
import re

from playwright.sync_api import expect

SECRETS = ("Roman", "Sędzia", "Kasia", "Żółć", "SEKRET")


def test_share_a_recording_open_it_without_login_and_revoke(vue_ui, vue_server):
    vue_ui.allow("status of 404")  # the revoked link below
    match_id = vue_server.make_match(level="III liga")
    video_id = vue_server.make_ready_video(match_id, label="SEKRET-ETYKIETA")

    outsider = vue_ui.page("outsider")  # a referee who is neither in the crew nor added the match
    outsider.goto(f"/matches/{match_id}")
    expect(outsider.get_by_role("heading", name="Nagrania")).to_be_visible()
    expect(outsider.get_by_role("button", name="Udostępnij nagranie")).to_have_count(0)

    coach = vue_ui.page("coach")
    coach.goto(f"/matches/{match_id}")
    expect(coach.get_by_role("button", name="Udostępnij nagranie")).to_be_visible()
    coach.get_by_label("Ważny przez").click()
    coach.get_by_role("option", name="30 dni").click()
    coach.get_by_role("button", name="Udostępnij nagranie").click()
    link = coach.get_by_label("Link do nagrania")
    expect(link).to_have_value(re.compile(r"/s/[A-Za-z0-9_-]{43}$"))
    url = link.input_value()
    expect(coach.get_by_text("po odświeżeniu strony nie da się go odczytać")).to_be_visible()
    links = coach.get_by_role("list", name="Aktywne linki do nagrania").locator(".q-item")
    expect(links).to_have_count(1)
    expect(links).to_contain_text("Wejścia: 0")
    coach.reload()  # the code is gone, the link stays in the list
    expect(coach.get_by_label("Link do nagrania")).to_have_count(0)
    expect(links).to_have_count(1)

    crew = vue_ui.page("referee")  # the referee of the match may share too, but not revoke somebody else's link
    crew.goto(f"/matches/{match_id}")
    expect(crew.get_by_role("button", name="Udostępnij nagranie")).to_be_visible()
    expect(crew.get_by_role("button", name=re.compile("Unieważnij"))).to_have_count(0)

    visitor = vue_ui.page()
    visitor.goto(url)
    expect(visitor.get_by_role("heading", name="Udostępnione nagranie")).to_be_visible()
    expect(visitor.get_by_role("heading", name="28.10.2026 · Legia – Wisła")).to_be_visible()
    expect(visitor.get_by_text("III liga")).to_be_visible()
    expect(visitor.locator("video-player video")).to_be_visible()
    download = visitor.get_by_role("link", name="Pobierz MP4")
    expect(download).to_have_attribute("href", re.compile(r"/s/[A-Za-z0-9_-]{43}/video/download$"))
    expect(visitor.get_by_text(re.compile(r"Link jest ważny do \d\d\.\d\d\.\d{4} \d\d:\d\d"))).to_be_visible()
    body = visitor.locator("main").inner_text()
    assert not [word for word in SECRETS if word in body], body
    reply = visitor.request.get(download.get_attribute("href"))
    assert reply.status == 200 and reply.headers["content-type"] == "video/mp4"
    assert vue_server.share_views(video_id) == [1]  # one visit, one count (the shell page and the files do not count)
    visitor.reload()
    expect(visitor.get_by_role("heading", name="Udostępnione nagranie")).to_be_visible()
    assert vue_server.share_views(video_id) == [2]

    coach.get_by_role("button", name=re.compile("Unieważnij")).click()
    coach.get_by_role("dialog").get_by_role("button", name="Unieważnij").click()
    expect(coach.get_by_role("list", name="Aktywne linki do nagrania")).to_have_count(0)
    visitor.reload()
    expect(visitor.get_by_role("alert")).to_contain_text("Link nie istnieje, wygasł albo został unieważniony.")
    assert vue_server.share_views(video_id) == [2]
