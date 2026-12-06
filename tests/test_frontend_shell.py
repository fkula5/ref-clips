import pytest
from fastapi.testclient import TestClient
from starlette.responses import JSONResponse

from app.frontend_shell import VueShell


@pytest.fixture
def shell_client(tmp_path):
    (tmp_path / "index.html").write_text("<div id='app'></div>", encoding="utf-8")

    async def downstream(scope, receive, send):
        response = JSONResponse({"path": scope["path"], "method": scope["method"]})
        await response(scope, receive, send)

    return TestClient(VueShell(downstream, directory=tmp_path))


@pytest.mark.parametrize("path", [
    "/matches", "/matches/new", "/matches/12/edit", "/matches/12/describe",
    "/clips", "/clips/new", "/clips/12", "/recordings/12/edit", "/groups/12/review",
    "/training-sets/3/clips/12", "/notifications/settings", "/admin/sheet-elements", "/admin/tags", "/admin/retention", "/admin/activity", "/admin/audit",
    "/administracja/audit",
    "/sheets/12/edit", "/self-assessments/12/edit", "/self-assessments/new", "/referees/12",
    "/klipy/12", "/klipy/nowy", "/samooceny/nowa", "/nagrania/12", "/s/example-code",
])
def test_shell_serves_canonical_and_former_browser_paths(shell_client, path):
    response = shell_client.get(path, headers={"Accept": "text/html"})
    assert response.text == "<div id='app'></div>"
    assert response.headers["Referrer-Policy"] == "no-referrer"
    head = shell_client.head(path, headers={"Accept": "text/html"})
    assert head.headers["Content-Type"].startswith("text/html")
    assert not head.content


@pytest.mark.parametrize("path", ["/no-such-page", "/matches/abc", "/clips/12/comments", "/notifications/bell",
                                  "/admin/activity/panel", "/login/extra", "/robots.txt", "/matches/12/videos-panel"])
def test_unknown_paths_get_the_shell_and_the_vue_router_shows_not_found(shell_client, path):
    assert shell_client.get(path, headers={"Accept": "text/html,application/xhtml+xml"}).text == "<div id='app'></div>"


@pytest.mark.parametrize("path", [
    "/health", "/api/frontend/session", "/api/upload-space", "/assets/app.js", "/uploads/7/clip", "/watch/abc",
    "/videos/5/stream", "/videos/5/download", "/clips/12/file", "/clips/12/download", "/clips/export.zip",
    "/matches/12/scoresheets/4/file", "/matches/12/scoresheets/4/download", "/self-assessments/12/pdf",
    "/self-assessments/12/zip", "/sets/3/clips/4/download", "/s/abc/zip", "/s/abc/video/file",
    "/s/abc/clips/2/download", "/clips/12/file/",
])
def test_files_api_and_redirect_routes_stay_with_fastapi_for_browsers(shell_client, path):
    response = shell_client.get(path, headers={"Accept": "text/html"})
    assert response.json() == {"path": path, "method": "GET"}


@pytest.mark.parametrize(("method", "path", "headers"), [
    ("GET", "/groups/12/review", {"Accept": "application/json"}),
    ("GET", "/matches/new", {"Accept": "application/json"}),
    ("GET", "/clips/12", {"Accept": "*/*"}),
    ("GET", "/clips/12", {}),
    ("GET", "/s/abc", {"Accept": "application/json"}),
    ("POST", "/matches/12/edit", {"Accept": "text/html"}),
    ("PUT", "/clips/12", {"Accept": "text/html"}),
    ("POST", "/clips", {"Accept": "text/html"}),
])
def test_only_html_navigations_get_the_shell(shell_client, method, path, headers):
    response = shell_client.request(method, path, headers=headers)
    assert response.json() == {"path": path, "method": method}


@pytest.mark.parametrize("host", ["v2.example.com", "example.com", "[::1]:8000", ""])
def test_shell_answers_on_every_host(shell_client, host):
    response = shell_client.get("/matches", headers={"Accept": "text/html", "Host": host})
    assert response.text == "<div id='app'></div>"


@pytest.mark.parametrize(("path", "target"), [
    ("/sets", "/training-sets"), ("/sets/3", "/training-sets/3"), ("/sets/3/clips/4", "/training-sets/3/clips/4"),
    ("/videos/5", "/recordings/5"), ("/videos/5/edit", "/recordings/5/edit"),
    ("/settings/notifications", "/notifications/settings"), ("/login", "/auth/login"),
    ("/forgot-password", "/auth/reset"),
])
def test_shell_maps_addresses_the_server_links_to(shell_client, path, target):
    response = shell_client.get(path + "?next=%2Fclips&t=3", headers={"Accept": "text/html"},
                               follow_redirects=False)
    assert response.status_code == 302
    assert response.headers["location"] == target + "?next=%2Fclips&t=3"


@pytest.mark.parametrize(("path", "target"), [
    ("/matches/12/delete", "/matches/12"), ("/groups/new", "/groups"), ("/groups/12/edit", "/groups/12"),
    ("/groups/12/delete", "/groups/12"), ("/sets/new", "/training-sets"), ("/sets/12/edit", "/training-sets/12"),
    ("/sets/12/delete", "/training-sets/12"), ("/sheets/12/delete", "/sheets/12"), ("/videos/12/notes", "/recordings/12"),
    ("/share-links/created", "/clips"), ("/clips/12/comments/3/edit", "/clips/12#komentarze"),
    ("/matches/12/comments/3/edit", "/matches/12#komentarze"), ("/groups/new/", "/groups"),
])
def test_shell_redirects_classic_only_pages_to_the_vue_page(shell_client, path, target):
    response = shell_client.get(path, headers={"Accept": "text/html"}, follow_redirects=False)
    assert response.status_code == 302
    assert response.headers["location"] == target
    assert response.headers["cache-control"] == "no-store"
    assert shell_client.head(path, headers={"Accept": "text/html"},
                            follow_redirects=False).headers["location"] == target
    assert shell_client.get(path, headers={"Accept": "application/json"}, follow_redirects=False).json()["path"] == path
    assert shell_client.post(path, headers={"Accept": "text/html"},
                            follow_redirects=False).json()["path"] == path


def test_shell_puts_the_query_before_the_fragment(shell_client):
    headers = {"Accept": "text/html"}
    response = shell_client.get("/clips/12/comments/3/edit?x=1", headers=headers, follow_redirects=False)
    assert response.headers["location"] == "/clips/12?x=1#komentarze"


def test_the_query_string_does_not_change_the_answer(shell_client):
    assert shell_client.get("/clips?view=x&page=2", headers={"Accept": "text/html"}).text == "<div id='app'></div>"


def test_shell_does_not_map_addresses_for_api_clients(shell_client):
    response = shell_client.get("/sets/3", headers={"Accept": "application/json"}, follow_redirects=False)
    assert response.json()["path"] == "/sets/3"


def test_the_login_page_answers_a_media_request_redirected_there_by_an_expired_session(shell_client):
    for accept in ("*/*", "video/webm,video/*;q=0.9,*/*;q=0.5", ""):
        response = shell_client.get("/auth/login?next=/clips/1/file", headers={"Accept": accept})
        assert response.status_code == 200 and response.text == "<div id='app'></div>", accept
