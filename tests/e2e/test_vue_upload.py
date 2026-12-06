"""Uploading a recording to a match on the Vue host: the notes preview, the accessible progress bar, a dropped
connection, a refresh in the middle, leaving the page and cancelling the current upload."""
import re

import pytest
from playwright.sync_api import expect
from sqlalchemy import select

from app.models import Clip, UploadSession, Video
from tests.e2e.support import CHUNK_KB, wait_until

NOTES = "0:20 Roman kroki\n0:35 U1 dlaczego nie blok?\nnie wiem kiedy to było"
PATCHES = re.compile(r"/uploads/[0-9a-f]+$")


@pytest.fixture(autouse=True)
def no_unfinished_uploads(vue_server):
    """The server allows one active upload per user, and some tests leave a paused one behind on purpose."""
    yield
    with vue_server.db() as db:
        for upload in db.scalars(select(UploadSession)):
            db.delete(upload)
        db.commit()
    for part in (vue_server.data_dir / "uploads").glob("tus-*.part"):
        part.unlink()


def open_match(vue_ui, role="admin"):
    match_id = vue_ui.server.make_match()
    page = vue_ui.page(role)
    page.goto(f"/matches/{match_id}")
    expect(page.get_by_role("heading", name="Dodaj nagranie")).to_be_visible()
    return page, match_id


def choose_file(page, vue_ui):
    page.get_by_label("Pliki wideo").set_input_files(str(vue_ui.server.sample))
    expect(page.get_by_role("button", name="Prześlij nagranie")).to_be_enabled()


def drop_after(page, state, allowed):
    """Resets every PATCH after `allowed` of them, like a connection that went away in the middle of the file."""
    def handler(route):
        if route.request.method != "PATCH":
            return route.continue_()
        state["patches"] += 1
        if state["block"] or state["patches"] > allowed:
            state["block"] = True
            return route.abort("connectionreset")
        return route.continue_()

    page.route(PATCHES, handler)


def uploads_left(vue_ui, match_id):
    with vue_ui.server.db() as db:
        return list(db.scalars(select(UploadSession).where(UploadSession.match_id == match_id)))


def video_of(vue_ui, match_id):
    with vue_ui.server.db() as db:
        return db.scalar(select(Video).where(Video.match_id == match_id))


def test_upload_with_a_notes_preview_creates_the_recording_and_the_clips(vue_ui):
    page, match_id = open_match(vue_ui)
    choose_file(page, vue_ui)
    page.get_by_label("Notatki do znaczników").fill(NOTES)
    page.get_by_role("button", name="Podgląd notatek").click()
    rows = page.locator("table tbody tr").filter(has_text=re.compile(r"^\d"))
    expect(rows).to_have_count(3)
    expect(rows.nth(0)).to_contain_text("0:20")
    expect(rows.nth(0)).to_contain_text("Roman Sędzia")
    expect(rows.nth(0)).to_contain_text("kroki")
    expect(rows.nth(1)).to_contain_text("Kasia Żółć")
    expect(rows.nth(1)).to_contain_text("blok / szarża")
    expect(rows.nth(2)).to_contain_text("brak")
    expect(page.get_by_role("status").filter(has_text="2 z 3 linii zamieni się w klipy")).to_be_visible()
    page.get_by_label("Notatki do znaczników").fill(NOTES + "\n")  # editing the text drops the stale preview
    expect(page.get_by_role("button", name="Podgląd notatek")).to_be_visible()
    expect(page.get_by_text("2 z 3 linii")).to_have_count(0)

    page.get_by_role("button", name="Prześlij nagranie").click()
    expect(page.get_by_text("nagranie przesłane")).to_be_visible(timeout=60_000)
    wait_until(page, lambda: video_of(vue_ui, match_id) is not None, message="nagranie nie powstało")
    with vue_ui.server.db() as db:
        clips = list(db.scalars(select(Clip).where(Clip.match_id == match_id).order_by(Clip.time_sec)))
    assert [c.time_sec for c in clips] == [20.0, 35.0]
    assert all(c.official_id and c.category_id and c.described_at is None for c in clips)


def test_the_progress_bar_is_labelled_and_shows_the_percentage_while_the_connection_is_down(vue_ui):
    vue_ui.allow(r"ERR_CONNECTION_RESET")
    page, match_id = open_match(vue_ui)
    state = {"patches": 0, "block": False}
    drop_after(page, state, 3)
    choose_file(page, vue_ui)
    page.get_by_role("button", name="Prześlij nagranie").click()
    wait_until(page, lambda: state["block"], message="upload nie doszedł do zerwania")

    bar = page.get_by_role("progressbar", name="Postęp przesyłania nagrania")
    expect(bar).to_be_visible()
    expect(page.get_by_text(re.compile(r"^\d+% \(\d+[,.]?\d* / \d+[,.]?\d* MB\)$"))).to_be_visible()
    expect(page.get_by_role("alert")).to_have_count(0)  # still retrying, not failed
    up, = uploads_left(vue_ui, match_id)
    assert 0 < up.offset_bytes < up.size_bytes

    state["block"], state["patches"] = False, -10_000
    expect(page.get_by_text("nagranie przesłane")).to_be_visible(timeout=60_000)
    assert video_of(vue_ui, match_id).size_bytes == vue_ui.server.sample.stat().st_size


def test_refresh_in_the_middle_warns_and_the_upload_resumes_where_it_stopped(vue_ui):
    vue_ui.allow(r"ERR_CONNECTION_RESET")
    page, match_id = open_match(vue_ui)
    dialogs = []
    page.on("dialog", lambda d: (dialogs.append(d.type), d.accept()))
    state = {"patches": 0, "block": False}
    drop_after(page, state, 4)
    choose_file(page, vue_ui)
    page.get_by_role("button", name="Prześlij nagranie").click()
    wait_until(page, lambda: state["block"], message="upload nie doszedł do miejsca przerwania")
    up, = uploads_left(vue_ui, match_id)
    offset_before, size = up.offset_bytes, up.size_bytes
    assert 0 < offset_before < size

    page.reload()  # the PATCH lock is held, so retries from the old page cannot append anything
    assert "beforeunload" in dialogs
    expect(page.get_by_role("heading", name="Dodaj nagranie")).to_be_visible()
    expect(page.get_by_role("progressbar")).to_have_count(0)
    assert uploads_left(vue_ui, match_id)[0].offset_bytes == offset_before

    page.unroute(PATCHES)
    requests = []
    page.on("request", lambda r: requests.append((r.method, r.url, r.headers.get("upload-offset")))
            if "/uploads/" in r.url else None)
    choose_file(page, vue_ui)
    page.get_by_role("button", name="Prześlij nagranie").click()
    expect(page.get_by_text("nagranie przesłane")).to_be_visible(timeout=60_000)
    assert not [r for r in requests if r[0] == "POST" and r[1].endswith("/uploads/")], requests
    patches = [r for r in requests if r[0] == "PATCH"]
    chunk = CHUNK_KB * 1024
    assert [int(p[2]) for p in patches] == list(range(offset_before, size, chunk)), patches
    assert video_of(vue_ui, match_id).size_bytes == size


def test_leaving_the_page_during_an_upload_asks_first_and_staying_keeps_it_running(vue_ui):
    vue_ui.allow(r"ERR_CONNECTION_RESET")
    page, match_id = open_match(vue_ui)
    state = {"patches": 0, "block": False}
    drop_after(page, state, 3)
    choose_file(page, vue_ui)
    page.get_by_role("button", name="Prześlij nagranie").click()
    wait_until(page, lambda: state["block"], message="upload nie doszedł do zerwania")

    dialog = page.get_by_role("dialog")
    page.get_by_role("link", name="Mecze", exact=True).first.click()
    expect(dialog.get_by_role("heading", name="Opuścić stronę?")).to_be_visible()
    dialog.get_by_role("button", name="Anuluj", exact=True).click()
    expect(dialog).to_have_count(0)
    expect(page).to_have_url(re.compile(rf"/matches/{match_id}$"))
    expect(page.get_by_role("progressbar")).to_be_visible()

    page.get_by_role("link", name="Mecze", exact=True).first.click()
    dialog.get_by_role("button", name="Wyjdź").click()
    expect(page).to_have_url(re.compile(r"/matches(\?.*)?$"))
    assert uploads_left(vue_ui, match_id)  # leaving pauses it; the session stays so it can be resumed


def test_cancelling_the_current_upload_removes_it_from_the_server(vue_ui):
    vue_ui.allow(r"ERR_CONNECTION_RESET")
    page, match_id = open_match(vue_ui)
    state = {"patches": 0, "block": False}
    drop_after(page, state, 2)
    choose_file(page, vue_ui)
    page.get_by_role("button", name="Prześlij nagranie").click()
    wait_until(page, lambda: state["block"], message="upload nie doszedł do zerwania")
    assert uploads_left(vue_ui, match_id)

    page.get_by_role("button", name="Anuluj przesyłanie").click()
    dialog = page.get_by_role("dialog")
    dialog.get_by_role("button", name="Anuluj", exact=True).click()  # backing out keeps it
    expect(dialog).to_have_count(0)
    expect(page.get_by_role("progressbar")).to_be_visible()
    assert uploads_left(vue_ui, match_id)

    page.get_by_role("button", name="Anuluj przesyłanie").click()
    dialog.get_by_role("button", name="Tak, anuluj").click()
    expect(page.get_by_text("Przesyłanie zostało anulowane")).to_be_visible()
    wait_until(page, lambda: not uploads_left(vue_ui, match_id), message="sesja uploadu nie została usunięta")
    expect(page.get_by_role("progressbar")).to_have_count(0)
    expect(page.get_by_role("button", name="Prześlij nagranie")).to_be_enabled()
    assert video_of(vue_ui, match_id) is None
    assert not list((vue_ui.server.data_dir / "uploads").glob("tus-*.part"))


def test_a_second_upload_by_the_same_user_is_refused_and_the_previous_one_can_be_cancelled(vue_ui, tmp_path):
    vue_ui.allow(r"ERR_CONNECTION_RESET|status of 409")
    first, match_id = open_match(vue_ui)
    state = {"patches": 0, "block": False}
    drop_after(first, state, 2)
    choose_file(first, vue_ui)
    first.get_by_role("button", name="Prześlij nagranie").click()
    wait_until(first, lambda: state["block"], message="upload nie doszedł do zerwania")
    assert uploads_left(vue_ui, match_id)
    # The upload is abandoned (tab closed); an open tab would keep retrying and start a new upload after the cancel.
    first.close()

    other_file = tmp_path / "inny-plik.mp4"
    other_file.write_bytes(vue_ui.server.sample.read_bytes()[:700_000])
    second = vue_ui.page("admin")
    second.goto(f"/matches/{match_id}")
    second.get_by_label("Pliki wideo").set_input_files(str(other_file))
    second.get_by_role("button", name="Prześlij nagranie").click()
    expect(second.get_by_role("alert")).to_contain_text("Masz niedokończone wgrywanie pliku")
    cancel = second.get_by_role("button", name="Anuluj poprzednie przesyłanie")
    cancel.click()
    second.get_by_role("dialog").get_by_role("button", name="Anuluj przesyłanie").click()
    expect(second.get_by_text("Poprzednie przesyłanie zostało anulowane.")).to_be_visible()
    expect(cancel).to_have_count(0)
    wait_until(second, lambda: not uploads_left(vue_ui, match_id), message="poprzednia sesja nie została usunięta")


def test_two_files_chosen_at_once_are_sent_one_after_another_with_separate_declarations(vue_ui, tmp_path):
    page, match_id = open_match(vue_ui)
    second_file = tmp_path / "druga-kwarta.mp4"
    second_file.write_bytes(vue_ui.server.sample.read_bytes())
    page.get_by_label("Pliki wideo").set_input_files([str(vue_ui.server.sample), str(second_file)])
    expect(page.get_by_text(f"Teraz przesyłasz {vue_ui.server.sample.name}.")).to_be_visible()

    def declare(quarter: str) -> None:
        page.get_by_label("Kwarty w pliku").click()
        page.get_by_role("option", name=quarter, exact=True).click()
        page.keyboard.press("Escape")

    declare("Q1")
    page.get_by_role("button", name="Prześlij nagranie").click()
    expect(page.get_by_text(f"{vue_ui.server.sample.name}: nagranie przesłane")).to_be_visible(timeout=60_000)
    expect(page.get_by_text(f"Teraz przesyłasz")).to_have_count(0)  # the second file is the only one left
    expect(page.get_by_text("druga-kwarta.mp4")).to_be_visible()
    declare("Q2")
    page.get_by_role("button", name="Prześlij nagranie").click()
    expect(page.get_by_text("druga-kwarta.mp4: nagranie przesłane")).to_be_visible(timeout=60_000)

    items = page.locator(".recording-row")
    expect(items).to_have_count(2, timeout=60_000)
    expect(items.filter(has_text=re.compile("zawiera: .*Q1"))).to_have_count(1)
    expect(items.filter(has_text=re.compile("zawiera: .*Q2"))).to_have_count(1)
    # a one-quarter file gets its start marker (0:00) at once, so there is nothing left to mark
    expect(page.get_by_text("Ustaw początki kwart")).to_have_count(0)
    expect(page.get_by_text("Konwersja:")).to_have_count(0, timeout=120_000)


def test_a_file_that_does_not_fit_now_is_flagged_before_sending(vue_ui):
    page, match_id = open_match(vue_ui)
    page.route("**/api/upload-space", lambda route: route.fulfill(json={
        "max_bytes": 6 * 1024 ** 3, "acceptable_bytes": 1000, "acceptable_label": "0 GB",
        "note": "Na serwerze brakuje teraz miejsca na nowe nagranie — spróbuj później.", "active": None}))
    page.get_by_label("Pliki wideo").set_input_files(str(vue_ui.server.sample))
    expect(page.get_by_role("status").filter(has_text="na serwerze zmieści się teraz plik do 0 GB")).to_be_visible()
    page.get_by_role("button", name="Prześlij nagranie").click()
    expect(page.get_by_role("alert")).to_contain_text("na serwerze zmieści się teraz plik do 0 GB")
    expect(page.get_by_role("progressbar")).to_have_count(0)
    assert not uploads_left(vue_ui, match_id)
    assert video_of(vue_ui, match_id) is None
