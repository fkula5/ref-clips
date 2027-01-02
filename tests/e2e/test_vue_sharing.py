"""Sharing clips on the Vue host: one clip link from creation to revocation, several clips from the library and the ZIP
(ported from test_share.py; a whole recording is covered in test_vue_share.py).
"""
import io
import re
import shutil
import zipfile

import pytest
from playwright.sync_api import expect
from tests.e2e.test_vue_player import play

SECRETS = ("Roman", "Sędzia", "Legia", "Wisła", "SEKRET-OPIS", "28.10.2026")


@pytest.fixture(scope="module")
def shared(vue_server):
    match_id = vue_server.make_match(level="III liga")
    video_id = vue_server.make_ready_video(match_id)
    ids = []
    for at, category in ((30.0, "kroki"), (34.0, "kroki"), (38.0, "aut")):
        clip_id = vue_server.insert_clip(video_id, at, official="CC", category=category, described=True, file=True,
                                         description="SEKRET-OPIS")
        shutil.copy(vue_server.sample, vue_server.data_dir / vue_server.clip(clip_id).clip_path)
        ids.append(clip_id)
    return {"match_id": match_id, "a": ids[0], "b": ids[1], "c": ids[2]}


def assert_code_not_in_server_log(server, url: str) -> None:
    code = url.rsplit("/", 1)[-1]
    log = server.log_tail("server", lines=100000)
    assert "/s/[ukryty]" in log and code not in log


def test_single_clip_link_from_creation_to_revocation(vue_ui, vue_server, shared):
    vue_ui.allow("status of 404")  # the revoked link below
    coach = vue_ui.page("coach")
    coach.goto(f"/clips/{shared['a']}")
    expect(coach.get_by_role("heading", name="Udostępnij klip")).to_be_visible()
    coach.get_by_role("button", name="Utwórz link").click()
    link = coach.get_by_label("Skopiuj utworzony link")
    expect(link).to_have_value(re.compile(r"/s/[A-Za-z0-9_-]{43}$"))
    url = link.input_value()
    assert url.startswith(vue_server.base_url + "/s/")

    guest = vue_ui.page()
    guest.goto(url)
    expect(guest.get_by_role("heading", name="Udostępniony klip", exact=True)).to_be_visible()
    expect(guest.get_by_role("heading", name="kroki")).to_be_visible()
    body = guest.locator("main").inner_text()
    assert "III liga" in body, body
    assert not [secret for secret in SECRETS if secret in body], body
    expect(guest.get_by_role("link")).to_have_count(1)  # only the download
    guest.wait_for_function("() => document.querySelector('video')?.readyState >= 1 && document.querySelector('video').duration > 0")
    play(guest, "document.querySelector('video')")
    guest.wait_for_function("() => document.querySelector('video')?.currentTime > 0.5")
    with guest.expect_download() as download:
        guest.get_by_role("link", name="Pobierz MP4").click()
    assert download.value.suggested_filename == "III-liga_kroki.mp4"
    assert download.value.path().stat().st_size > 10_000
    assert guest.context.cookies() == []

    coach.goto(f"/clips/{shared['a']}")
    links = coach.get_by_role("listitem").filter(has_text="Ważny do")
    expect(links).to_have_count(1)
    expect(links).to_contain_text("Wejścia 1")
    links.get_by_role("button", name="Unieważnij").click()
    coach.get_by_role("dialog").get_by_role("button", name="Unieważnij").click()
    expect(links).to_have_count(0)
    guest.reload()
    expect(guest.get_by_role("alert").filter(has_text="Link nie istnieje, wygasł albo został unieważniony.")).to_be_visible()
    expect(guest.locator("video")).to_have_count(0)
    assert_code_not_in_server_log(vue_server, url)


def test_a_referee_who_is_not_the_author_cannot_share_a_clip(vue_ui, shared):
    page = vue_ui.page("outsider")
    page.goto(f"/clips/{shared['a']}")
    expect(page.get_by_role("heading", name="Klip 0:30")).to_be_visible()
    expect(page.get_by_role("button", name="Utwórz link")).to_have_count(0)
    page.goto(f"/clips?match_id={shared['match_id']}")
    expect(page.locator(".clip-result")).to_have_count(3)
    expect(page.get_by_role("checkbox", name=re.compile("Zaznacz klip"))).to_have_count(0)


def test_several_clips_from_the_library_share_link_and_one_zip(vue_ui, vue_server, shared):
    coach = vue_ui.page("coach")
    coach.goto(f"/clips?match_id={shared['match_id']}")
    boxes = coach.get_by_role("checkbox", name=re.compile("Zaznacz klip"))
    expect(boxes).to_have_count(3)
    expect(coach.get_by_role("button", name="Udostępnij wybrane")).to_have_count(0)
    boxes.nth(0).check()
    expect(coach.get_by_text("Zaznaczone: 1")).to_be_visible()
    boxes.nth(1).check()
    boxes.nth(2).check()
    expect(coach.get_by_text("Zaznaczone: 3")).to_be_visible()
    choose_days(coach, "30")
    coach.get_by_role("button", name="Udostępnij wybrane").click()
    link = coach.get_by_label("Skopiuj link")
    expect(link).to_have_value(re.compile(r"/s/[A-Za-z0-9_-]{43}$"))
    url = link.input_value()

    guest = vue_ui.page()
    guest.goto(url)
    expect(guest.get_by_role("heading", name="Udostępnione klipy", exact=True)).to_be_visible()
    expect(guest.locator("video")).to_have_count(3)
    expect(guest.get_by_role("link", name="Pobierz klipy jako ZIP")).to_be_visible()
    body = guest.locator("main").inner_text()
    assert not [secret for secret in SECRETS if secret in body], body
    with guest.expect_download() as download:
        guest.get_by_role("link", name="Pobierz klipy jako ZIP").click()
    assert download.value.suggested_filename == "klipy.zip"
    archive = zipfile.ZipFile(io.BytesIO(download.value.path().read_bytes()))
    assert archive.namelist() == ["III-liga_kroki.mp4", "III-liga_kroki_2.mp4", "III-liga_aut.mp4"]
    assert archive.testzip() is None and all(item.file_size > 10_000 for item in archive.infolist())
    assert guest.context.cookies() == []
    assert_code_not_in_server_log(vue_server, url)


def choose_days(page, days: str) -> None:
    page.get_by_label("Ważny przez", exact=True).click()
    page.get_by_role("option", name=f"{days} dni", exact=True).click()
    expect(page.locator(".share-days")).to_contain_text(f"{days} dni")
    label = page.locator(".share-days .q-field__label")
    assert label.evaluate("el => el.scrollWidth <= el.clientWidth"), "the validity select cuts its label off"
