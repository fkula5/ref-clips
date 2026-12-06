"""The Vue interface is served on every host.

The wiring is decided when app.main is imported, so each configuration runs tests/vue_host_probe.py in its own
interpreter against a throw-away data directory and a fake build of the frontend.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SHELL = "<div id='app'>vue-shell</div>"
V2, CLASSIC = "v2.example.test", "example.test"
HOSTS = [V2, "V2.Example.Test:8443", CLASSIC, "other.example.test"]


def probe(tmp_path, hosts, **env):
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text(SHELL, encoding="utf-8")
    (dist / "assets" / "app.js").write_text("console.log(1)", encoding="utf-8")
    child_env = {k: v for k, v in os.environ.items() if not k.startswith("REFCLIPS_") and k != "DATABASE_URL"}
    child_env.update(REFCLIPS_DATA_DIR=str(tmp_path / "data"), REFCLIPS_FRONTEND_DIST=str(dist),
                     PYTHONPATH=str(ROOT), **env)
    (tmp_path / "data").mkdir()
    return subprocess.run([sys.executable, str(ROOT / "tests" / "vue_host_probe.py"), *hosts], cwd=ROOT, env=child_env,
                          capture_output=True, text=True)


@pytest.fixture(scope="module")
def hosts_run(tmp_path_factory):
    result = probe(tmp_path_factory.mktemp("hosts"), HOSTS)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)["hosts"]


def is_shell(snap):
    return snap["status"] == 200 and snap["text"] == SHELL


def test_shell_serves_implemented_routes_on_every_host(hosts_run):
    for host in HOSTS:
        seen = hosts_run[host]["anon"]
        for path in ("/matches", "/clips", "/clips/new", "/clips/12", "/admin", "/admin/users", "/admin/tags", "/admin/activity", "/admin/audit", "/s/abc", "/unsubscribe/abc"):
            assert is_shell(seen[path]), (host, path)
        assert seen["/matches"]["referrer"] == "no-referrer"
        assert "Accept" in seen["/matches"]["vary"]
        assert hosts_run[host]["user"]["/matches"]["text"] == SHELL
        assert hosts_run[host]["user"]["/admin/retention"]["text"] == SHELL
        for path in ("/admin/tags", "/admin/activity", "/admin/audit", "/clips/new", "/self-assessments/new"):
            assert hosts_run[host]["user"][path]["text"] == SHELL, (host, path)


def test_pages_without_a_vue_screen_and_the_classic_view_stay_classic(hosts_run):
    for host in HOSTS:
        seen = hosts_run[host]
        assert seen["anon"]["/clips/12/file"]["location"].startswith("/login?next=")  # files are not Vue screens
        assert seen["user"]["/self-assessments/new?view=classic"]["text"] != SHELL
        for path in ("/admin/activity?view=classic", "/admin/audit?view=classic"):
            page = seen["user"][path]
            assert page["status"] == 200 and page["text"] != SHELL and "<html" in page["text"].lower(), path
        assert seen["anon"]["/clips?view=classic"]["location"] == "/login?next=/clips%3Fview%3Dclassic"
        assert seen["user"]["/admin/retention?view=classic"]["text"] != SHELL
        for path in ("/s/abc/zip", "/s/abc/clips/1/file"):
            assert not is_shell(seen["anon"][path]), path


def test_classic_addresses_the_server_links_to_are_mapped_on_every_host(hosts_run):
    for host in HOSTS:
        anon = hosts_run[host]["anon"]
        assert anon["/sets/3"]["location"] == "/training-sets/3"
        assert anon["/sets/3/clips/4"]["location"] == "/training-sets/3/clips/4"
        assert anon["/videos/5?t=3"]["location"] == "/recordings/5?t=3"
        assert anon["/videos/5/edit"]["location"] == "/recordings/5/edit"
        assert anon["/settings/notifications"]["location"] == "/notifications/settings"
        assert anon["/login"]["location"] == "/auth/login"
        assert anon["/forgot-password"]["location"] == "/auth/reset"
        assert anon["/login"]["status"] == 302


def test_api_and_static_routes_are_not_the_shell_on_every_host(hosts_run):
    for host in HOSTS:
        seen = hosts_run[host]
        assert seen["json_session"]["status"] == 401
        assert seen["json_share"]["status"] == 404 and seen["json_share"]["type"].startswith("application/json")
        assert seen["static"]["status"] == 200 and not is_shell(seen["static"])
        assert not is_shell(seen["health"]) and seen["health"]["type"].startswith("application/json")
        assert seen["assets"]["status"] == 200 and "console.log" in seen["assets"]["text"]
    assert is_shell(hosts_run[V2]["anon"]["/s/abc"])


def test_htmx_requests_are_never_the_shell(hosts_run):
    assert all(hosts_run[host]["hx"]["text"] != SHELL for host in HOSTS)


def test_csrf_and_cookies_work_on_every_host(hosts_run):
    for seen in hosts_run.values():
        assert seen["csrf"]["same_token"], "the bootstrap must not rotate the cookie"
        assert len(seen["csrf"]["first"]["set_cookie"]) == 1 and seen["csrf"]["second"]["set_cookie"] == []
        assert seen["login_without_csrf"]["status"] == 403
        assert seen["login"]["status"] == 200
        assert seen["post_without_token"]["status"] == 403
        assert seen["post_with_token"]["status"] == 204
        cookies = [c.lower() for c in (*seen["csrf"]["first"]["set_cookie"], *seen["login"]["set_cookie"])]
        assert cookies and not any("domain=" in c for c in cookies)
        assert all("httponly" in c and "samesite=lax" in c for c in cookies)


def test_the_start_fails_without_the_build(tmp_path):
    (tmp_path / "data").mkdir()
    env = {k: v for k, v in os.environ.items() if not k.startswith("REFCLIPS_") and k != "DATABASE_URL"}
    env.update(REFCLIPS_DATA_DIR=str(tmp_path / "data"), REFCLIPS_FRONTEND_DIST=str(tmp_path / "missing"),
               PYTHONPATH=str(ROOT))
    result = subprocess.run([sys.executable, "-c", "import app.main"], cwd=ROOT, env=env, capture_output=True, text=True)
    assert result.returncode != 0 and "The built frontend is missing" in result.stderr
    assert "npm run build" in result.stderr and "REFCLIPS_FRONTEND_DIST" in result.stderr


def test_the_removed_host_variables_are_ignored(tmp_path):
    result = probe(tmp_path, [CLASSIC], REFCLIPS_VUE_HOSTS="v2.example.test, not a host!", REFCLIPS_VUE_FRONTEND="0")
    assert result.returncode == 0, result.stderr
    assert is_shell(json.loads(result.stdout)["hosts"][CLASSIC]["anon"]["/matches"])


def test_watch_room_websocket_accepts_every_host_and_rejects_foreign_origins(monkeypatch):
    from app import config
    from app.routers.watch import origin_allowed
    monkeypatch.setattr(config, "PUBLIC_URL", "https://example.test")
    assert origin_allowed(V2, f"https://{V2}")
    assert origin_allowed(CLASSIC, f"https://{CLASSIC}")
    assert origin_allowed(V2, "https://example.test")  # the public URL is allowed as before
    assert not origin_allowed(V2, "https://evil.test")
    assert not origin_allowed(V2, None)


def test_classic_view_is_recorded_in_the_audit_log_on_every_host(hosts_run):
    # Only the signed-in requests that the shell would have answered and the page served (the admin has no
    # self-assessments, so that 403 is not recorded); anonymous ones end in a login redirect.
    expected = [("view.classic", f"Użycie klasycznego widoku (?view=classic): {template}", "Admin (admin@example.com)")
                for template in ("/admin/retention", "/admin/activity", "/admin/audit", "/groups/new")]
    for host in HOSTS:
        assert hosts_run[host]["classic_events"] == [list(e) for e in expected], host


def test_classic_only_pages_redirect_to_the_vue_pages(hosts_run):
    for host in HOSTS:
        seen = hosts_run[host]["user"]
        assert (seen["/groups/new"]["status"], seen["/groups/new"]["location"]) == (302, "/groups"), host
        assert seen["/sets/new"]["location"] == "/training-sets"
        classic_page = seen["/groups/new?view=classic"]
        assert classic_page["status"] == 200 and "<form" in classic_page["text"]


def test_error_pages_are_standalone_and_lead_back_to_the_app_on_every_host(hosts_run):
    for host in HOSTS:
        for who in ("user", "anon", "form"):
            page = hosts_run[host]["errors"][who]
            assert page["status"] == 404 and page["type"].startswith("text/html"), who
            assert "Nie znaleziono" in page["text"] and 'href="/matches">Wróć do aplikacji</a>' in page["text"], who
            assert "prefers-color-scheme: dark" in page["text"] and "<link" not in page["text"], who
            assert "/static/" not in page["text"] and "view=classic" not in page["text"] and "/login" not in page["text"], who
        assert hosts_run[host]["errors"]["json"]["type"].startswith("application/json")
