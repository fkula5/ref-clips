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


@pytest.fixture
def host_client(tmp_path):
    (tmp_path / "index.html").write_text("<div id='app'></div>", encoding="utf-8")

    async def downstream(scope, receive, send):
        await JSONResponse({"path": scope["path"]})(scope, receive, send)

    return TestClient(VueShell(downstream, directory=tmp_path, hosts=frozenset({"v2.example.com", "[::1]"})))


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


@pytest.mark.parametrize(("method", "path", "headers"), [
    ("GET", "/groups/12/review", {"Accept": "application/json"}),
    ("GET", "/matches/new", {"Accept": "application/json"}),
    ("GET", "/admin/tags", {"Accept": "application/json"}),
    ("GET", "/admin/activity", {"Accept": "application/json"}),
    ("GET", "/admin/audit", {"Accept": "application/json"}),
    ("GET", "/admin/activity/panel", {"Accept": "text/html"}),
    ("GET", "/admin/audit?view=classic", {"Accept": "text/html"}),
    ("POST", "/admin/activity/uploads/cancel", {"Accept": "text/html"}),
    ("GET", "/clips/new", {"Accept": "application/json"}),
    ("GET", "/self-assessments/new", {"Accept": "application/json"}),
    ("GET", "/self-assessments/new?view=classic", {"Accept": "text/html"}),
    ("GET", "/self-assessments/12/pdf", {"Accept": "text/html"}),
    ("GET", "/self-assessments/12/zip", {"Accept": "text/html"}),
    ("GET", "/share-links/created", {"Accept": "text/html"}),
    ("GET", "/watch/abc", {"Accept": "text/html"}),
    ("GET", "/notifications/bell", {"Accept": "text/html"}),
    ("GET", "/clips/12/file", {"Accept": "text/html"}),
    ("GET", "/matches/12/scoresheets/4/download", {"Accept": "text/html"}),
    ("GET", "/clips?view=classic", {"Accept": "text/html"}),
    ("GET", "/clips/12", {"Accept": "text/html", "HX-Request": "true"}),
    ("POST", "/matches/12/edit", {"Accept": "text/html"}),
])
def test_shell_leaves_api_files_and_classic_pages_to_fastapi(shell_client, method, path, headers):
    response = shell_client.request(method, path, headers=headers)
    assert response.json() == {"path": path.split("?")[0], "method": method}


@pytest.mark.parametrize(("host", "served"), [
    ("v2.example.com", True), ("V2.Example.COM", True), ("v2.example.com:8443", True), ("v2.example.com.", True),
    ("[::1]:8000", True), ("example.com", False), ("evil.v2.example.com", False), ("v2.example.com.evil.com", False),
    ("", False),
])
def test_shell_answers_only_on_the_configured_hosts(host_client, host, served):
    response = host_client.get("/matches", headers={"Accept": "text/html", "Host": host})
    assert (response.text == "<div id='app'></div>") is served


@pytest.mark.parametrize(("path", "target"), [
    ("/sets", "/training-sets"), ("/sets/3", "/training-sets/3"), ("/sets/3/clips/4", "/training-sets/3/clips/4"),
    ("/videos/5", "/recordings/5"), ("/videos/5/edit", "/recordings/5/edit"),
    ("/settings/notifications", "/notifications/settings"), ("/login", "/auth/login"),
    ("/forgot-password", "/auth/reset"),
])
def test_shell_maps_addresses_the_server_links_to(host_client, path, target):
    response = host_client.get(path + "?next=%2Fclips&t=3", headers={"Accept": "text/html", "Host": "v2.example.com"},
                               follow_redirects=False)
    assert response.status_code == 302
    assert response.headers["location"] == target + "?next=%2Fclips&t=3"
    other = host_client.get(path, headers={"Accept": "text/html", "Host": "example.com"}, follow_redirects=False)
    assert other.json() == {"path": path}


@pytest.mark.parametrize("path", ["/sets/new", "/sets/3/edit", "/sets/3/delete", "/videos/5/download", "/videos/5/stream",
                                  "/videos/5/notes", "/login/extra"])
def test_shell_leaves_the_other_classic_addresses_alone(host_client, path):
    response = host_client.get(path, headers={"Accept": "text/html", "Host": "v2.example.com"}, follow_redirects=False)
    assert response.json() == {"path": path}


def test_shell_does_not_map_addresses_for_api_clients_or_the_classic_view(host_client):
    for headers, path in (({"Accept": "application/json"}, "/sets/3"), ({"Accept": "text/html"}, "/sets/3?view=classic")):
        response = host_client.get(path, headers={**headers, "Host": "v2.example.com"}, follow_redirects=False)
        assert response.json() == {"path": "/sets/3"}
