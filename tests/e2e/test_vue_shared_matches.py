"""Shared matches with the switch on (WS-09 to WS-11), on a server of their own: another organization opens a match
it did not add, sees it marked, offers nothing it may not do there and writes only its own rows.
"""
import re
import shutil
import tempfile
from pathlib import Path

import pytest
from playwright.sync_api import expect
from sqlalchemy import select

from app.models import DEFAULT_WORKSPACE_ID, Comment, Notification, Rating, User, Workspace
from tests.e2e.conftest import UI, VUE_DIST, vue_login
from tests.e2e.support import USERS, Server

ORGANIZATION = "RC 2026/27"
MARK = "Mecz z innej organizacji"


class SharingServer(Server):
    def env(self) -> dict[str, str]:
        return {**super().env(), "REFCLIPS_SHARED_MATCHES": "1"}


@pytest.fixture(scope="module")
def sharing_server(sample_video):
    workdir = Path(tempfile.mkdtemp(prefix="refclips-e2e-shared-"))
    server = SharingServer(workdir, sample_video, VUE_DIST)
    try:
        server.start()
        yield server
    finally:
        server.stop()
        shutil.rmtree(workdir, ignore_errors=True)


@pytest.fixture()
def sharing_ui(browser, sharing_server):
    helper = UI(browser, sharing_server, {})
    helper.allow(r"status of 401 .*/api/frontend/session")  # every test signs in from a signed-out page
    yield helper
    helper.close()


def signed_in(ui: UI, who: str):
    page = ui.page()
    vue_login(page, USERS[who][0])
    page.wait_for_url("**/matches")
    return page


def switch_to(page, name: str) -> None:
    page.locator(".workspace-switcher").click()
    page.get_by_role("option", name=name, exact=True).click()
    expect(page.locator(".workspace-switcher")).to_contain_text(name)


def test_a_home_match_opened_from_another_organization(sharing_ui, sharing_server):
    server = sharing_server
    with server.db() as db:
        workspace = Workspace(name=ORGANIZATION)
        db.add(workspace)
        db.commit()
        db.get(User, server.users["coach2"]).set_member_roles(workspace.id, {"coach"})
        db.get(User, server.users["referee"]).set_member_roles(workspace.id, {"referee"})
        db.commit()
        other = workspace.id
    match_id = server.make_match(team_a="Sokół", team_b="Orzeł")
    video_id = server.make_ready_video(match_id)
    clip_id = server.insert_clip(video_id, 10.0, official="CC", category="kroki", described=True,
                                 description="Kroki przy wejściu", file=True)

    coach = signed_in(sharing_ui, "coach2")
    expect(coach.get_by_text(MARK)).to_have_count(0)
    switch_to(coach, ORGANIZATION)
    expect(coach.get_by_role("heading", name="Sokół – Orzeł")).to_be_visible()
    expect(coach.get_by_text(MARK)).to_be_visible()

    coach.get_by_role("heading", name="Sokół – Orzeł").click()
    expect(coach).to_have_url(re.compile(rf"/matches/{match_id}$"))
    expect(coach.get_by_text(MARK)).to_be_visible()
    for name in ("Edytuj", "Usuń mecz", "Usuń nagranie", "Edytuj nagranie"):
        expect(coach.get_by_role("button", name=name, exact=True)).to_have_count(0)
        expect(coach.get_by_role("link", name=name, exact=True)).to_have_count(0)
    expect(coach.get_by_role("button", name="Dodaj komentarz")).to_have_count(0)

    coach.goto(f"/recordings/{video_id}")
    expect(coach.get_by_text(MARK)).to_be_visible()
    expect(coach.get_by_role("button", name=re.compile("^Wytnij"))).to_have_count(0)
    expect(coach.get_by_role("link", name="Pobierz nagranie")).to_have_count(0)

    coach.goto(f"/clips/{clip_id}")
    expect(coach.get_by_text(MARK)).to_be_visible()
    expect(coach.get_by_text("Kroki przy wejściu").first).to_be_visible()
    expect(coach.get_by_role("button", name="Usuń klip")).to_have_count(0)
    coach.get_by_label("Dodaj komentarz").fill("Uwaga z drugiej organizacji")
    coach.get_by_role("button", name="Zapisz komentarz").click()
    expect(coach.get_by_text("Uwaga z drugiej organizacji")).to_be_visible()
    with server.db() as db:
        assert db.scalars(select(Comment.workspace_id).where(Comment.clip_id == clip_id)).all() == [other]
        assert not db.scalars(select(Rating)).all()

    # The referee, looking at the home organization, sees nothing of it there; the notification takes them over.
    referee = signed_in(sharing_ui, "referee")
    referee.goto(f"/clips/{clip_id}")
    expect(referee.get_by_text("Kroki przy wejściu").first).to_be_visible()
    expect(referee.get_by_text("Uwaga z drugiej organizacji")).to_have_count(0)
    expect(referee.get_by_text(MARK)).to_have_count(0)
    referee.goto("/notifications")
    referee.get_by_role("button", name="Otwórz").click()
    expect(referee).to_have_url(re.compile(rf"/clips/{clip_id}#komentarze$"))
    expect(referee.locator(".workspace-switcher")).to_contain_text(ORGANIZATION)
    expect(referee.get_by_text("Uwaga z drugiej organizacji")).to_be_visible()

    # A link from the e-mail summary names the organization of the event and loses the parameter on arrival.
    switch_to(referee, "PZK")
    referee.goto(f"/clips/{clip_id}?organization={other}#komentarze")
    expect(referee).to_have_url(re.compile(rf"/clips/{clip_id}#komentarze$"))
    expect(referee.locator(".workspace-switcher")).to_contain_text(ORGANIZATION)
    with server.db() as db:
        assert {n.context_workspace_id for n in db.scalars(select(Notification))} == {other}
    assert other != DEFAULT_WORKSPACE_ID

    # Whoever decides about membership is told what it shows.
    admin = signed_in(sharing_ui, "admin")
    admin.goto(f"/matches/{match_id}")
    admin.get_by_role("button", name="Usuń mecz").click()
    dialog = admin.get_by_role("dialog")
    expect(dialog).to_contain_text("widoczny także w innej organizacji")
    dialog.get_by_role("button", name="Anuluj").click()
    admin.goto(f"/workspaces/{other}")
    expect(admin.get_by_role("note")).to_contain_text("całą historię meczów tej osoby")
