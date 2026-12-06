"""The Vue interface is served per host (REFCLIPS_VUE_HOSTS); the classic host keeps the classic one.

The wiring is decided when app.main is imported, so each configuration runs tests/vue_host_probe.py in its own
interpreter against a throw-away data directory and a fake build of the frontend.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from app import config

ROOT = Path(__file__).resolve().parent.parent
SHELL = "<div id='app'>vue-shell</div>"
V2, CLASSIC = "v2.example.test", "example.test"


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
    result = probe(tmp_path_factory.mktemp("hosts"), [V2, "V2.Example.Test:8443", CLASSIC, "v2.example.test.evil.test",
                                                       "xv2.example.test"],
                   REFCLIPS_VUE_HOSTS=f"{V2.upper()}, other.example.test")
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)["hosts"]


def is_shell(snap):
    return snap["status"] == 200 and snap["text"] == SHELL


def test_vue_host_serves_the_shell_for_implemented_routes(hosts_run):
    for host in (V2, "V2.Example.Test:8443"):
        seen = hosts_run[host]["anon"]
        for path in ("/matches", "/clips", "/clips/new", "/clips/12", "/admin", "/admin/users", "/admin/tags", "/admin/activity", "/admin/audit", "/s/abc", "/unsubscribe/abc"):
            assert is_shell(seen[path]), (host, path)
        assert seen["/matches"]["referrer"] == "no-referrer"
        assert "Accept" in seen["/matches"]["vary"]
        assert hosts_run[host]["user"]["/matches"]["text"] == SHELL
        assert hosts_run[host]["user"]["/admin/retention"]["text"] == SHELL
        for path in ("/admin/tags", "/admin/activity", "/admin/audit", "/clips/new", "/self-assessments/new"):
            assert hosts_run[host]["user"][path]["text"] == SHELL, (host, path)


def test_classic_host_is_unchanged(hosts_run):
    for host in (CLASSIC, "v2.example.test.evil.test", "xv2.example.test"):
        seen = hosts_run[host]
        assert not any(is_shell(s) for s in (*seen["anon"].values(), *seen["user"].values())), host
        assert seen["anon"]["/clips"]["status"] == 303
        assert seen["anon"]["/clips"]["location"] == "/login?next=/clips"
        assert seen["anon"]["/login"]["status"] == 200 and "csrf_token" in seen["anon"]["/login"]["text"]
        assert seen["anon"]["/sets/3"]["location"] == "/login?next=/sets/3"
        assert seen["anon"]["/videos/5?t=3"]["status"] == 303
        assert seen["anon"]["/forgot-password"]["status"] == 200
        assert seen["assets"]["status"] == 200  # hashed bundle files carry no data; they are served on any host


def test_pages_without_a_vue_screen_and_the_classic_view_stay_classic_on_the_vue_host(hosts_run):
    seen = hosts_run[V2]
    assert seen["anon"]["/clips/12/file"]["location"].startswith("/login?next=")  # files are not Vue screens
    assert seen["user"]["/self-assessments/new?view=classic"]["text"] != SHELL
    for path in ("/admin/activity?view=classic", "/admin/audit?view=classic"):
        page = seen["user"][path]
        assert page["status"] == 200 and page["text"] != SHELL and "<html" in page["text"].lower(), path
    assert seen["anon"]["/clips?view=classic"]["location"] == "/login?next=/clips%3Fview%3Dclassic"
    assert seen["user"]["/admin/retention?view=classic"]["text"] != SHELL
    for path in ("/s/abc/zip", "/s/abc/clips/1/file"):
        assert seen["anon"][path]["text"] == hosts_run[CLASSIC]["anon"][path]["text"], path


def test_classic_addresses_the_server_links_to_are_mapped_on_the_vue_host(hosts_run):
    anon = hosts_run[V2]["anon"]
    assert anon["/sets/3"]["location"] == "/training-sets/3"
    assert anon["/sets/3/clips/4"]["location"] == "/training-sets/3/clips/4"
    assert anon["/videos/5?t=3"]["location"] == "/recordings/5?t=3"
    assert anon["/videos/5/edit"]["location"] == "/recordings/5/edit"
    assert anon["/settings/notifications"]["location"] == "/notifications/settings"
    assert anon["/login"]["location"] == "/auth/login"
    assert anon["/forgot-password"]["location"] == "/auth/reset"
    assert anon["/login"]["status"] == 302


def test_api_share_and_static_routes_answer_the_same_on_every_host(hosts_run):
    reference = hosts_run[CLASSIC]
    for host in (V2, "V2.Example.Test:8443"):
        for key in ("json_session", "json_share", "static", "health"):
            seen, expected = hosts_run[host][key], reference[key]
            assert (seen["status"], seen["type"], seen["text"]) == (expected["status"], expected["type"], expected["text"]), (host, key)
    assert reference["json_session"]["status"] == 401
    assert reference["json_share"]["status"] == 404 and reference["json_share"]["type"].startswith("application/json")
    assert hosts_run[V2]["assets"]["status"] == 200 and "console.log" in hosts_run[V2]["assets"]["text"]
    assert is_shell(hosts_run[V2]["anon"]["/s/abc"]) and not is_shell(reference["anon"]["/s/abc"])


def test_htmx_requests_are_never_the_shell(hosts_run):
    assert hosts_run[V2]["hx"]["text"] != SHELL


def test_csrf_and_cookies_work_on_the_vue_host(hosts_run):
    for host in (V2, "V2.Example.Test:8443", CLASSIC):
        seen = hosts_run[host]
        assert seen["csrf"]["same_token"], "the bootstrap must not rotate the cookie"
        assert len(seen["csrf"]["first"]["set_cookie"]) == 1 and seen["csrf"]["second"]["set_cookie"] == []
        assert seen["login_without_csrf"]["status"] == 403
        assert seen["login"]["status"] == 200
        assert seen["post_without_token"]["status"] == 403
        assert seen["post_with_token"]["status"] == 204
        cookies = [c.lower() for c in (*seen["csrf"]["first"]["set_cookie"], *seen["login"]["set_cookie"])]
        assert cookies and not any("domain=" in c for c in cookies)
        assert all("httponly" in c and "samesite=lax" in c for c in cookies)


def test_vue_frontend_flag_turns_the_shell_on_for_every_host(tmp_path):
    result = probe(tmp_path, [CLASSIC, V2], REFCLIPS_VUE_FRONTEND="1")
    assert result.returncode == 0, result.stderr
    seen = json.loads(result.stdout)["hosts"]
    for host in (CLASSIC, V2):
        assert is_shell(seen[host]["anon"]["/matches"]) and seen[host]["anon"]["/clips/12/file"]["status"] == 303


def test_nothing_changes_without_configuration(tmp_path):
    result = probe(tmp_path, [CLASSIC, V2])
    assert result.returncode == 0, result.stderr
    seen = json.loads(result.stdout)["hosts"]
    for host in (CLASSIC, V2):
        assert not any(is_shell(s) for s in seen[host]["anon"].values())
        assert seen[host]["anon"]["/clips"]["location"] == "/login?next=/clips"
        assert seen[host]["assets"]["status"] == 404  # no /assets mount


def test_a_vue_host_without_a_build_stops_the_start(tmp_path):
    (tmp_path / "data").mkdir()
    env = {k: v for k, v in os.environ.items() if not k.startswith("REFCLIPS_") and k != "DATABASE_URL"}
    env.update(REFCLIPS_DATA_DIR=str(tmp_path / "data"), REFCLIPS_FRONTEND_DIST=str(tmp_path / "missing"),
               REFCLIPS_VUE_HOSTS=V2, PYTHONPATH=str(ROOT))
    result = subprocess.run([sys.executable, "-c", "import app.main"], cwd=ROOT, env=env, capture_output=True, text=True)
    assert result.returncode != 0 and "needs the built frontend" in result.stderr


@pytest.mark.parametrize(("value", "expected"), [
    ("", frozenset()), ("v2.example.com", {"v2.example.com"}), ("V2.Example.COM, b.example.com  c.example.com.",
                                                                 {"v2.example.com", "b.example.com", "c.example.com"}),
    ("localhost 127.0.0.1", {"localhost", "127.0.0.1"}),
])
def test_vue_hosts_are_parsed_case_insensitively(monkeypatch, value, expected):
    monkeypatch.setenv("REFCLIPS_X_HOSTS", value)
    assert config._hosts("REFCLIPS_X_HOSTS") == expected


@pytest.mark.parametrize("value", ["https://v2.example.com", "v2.example.com:8443", "v2.example.com/path", "*.example.com", "a b;c", "-a.com"])
def test_bad_vue_hosts_stop_the_start(monkeypatch, value):
    monkeypatch.setenv("REFCLIPS_X_HOSTS", value)
    with pytest.raises(ValueError, match="REFCLIPS_X_HOSTS"):
        config._hosts("REFCLIPS_X_HOSTS")


def test_watch_room_websocket_accepts_the_vue_host_and_rejects_foreign_origins(monkeypatch):
    from app.routers.watch import origin_allowed
    monkeypatch.setattr(config, "PUBLIC_URL", "https://example.test")
    assert origin_allowed(V2, f"https://{V2}")
    assert origin_allowed(CLASSIC, f"https://{CLASSIC}")
    assert origin_allowed(V2, "https://example.test")  # the public URL is allowed as before
    assert not origin_allowed(V2, "https://evil.test")
    assert not origin_allowed(V2, None)


def test_classic_view_on_a_vue_host_is_recorded_in_the_audit_log(hosts_run):
    # Only the signed-in requests that the shell would have answered and the page served (the admin has no
    # self-assessments, so that 403 is not recorded); anonymous ones end in a login redirect.
    expected = [("view.classic", f"Użycie klasycznego widoku (?view=classic): {template}", "Admin (admin@example.com)")
                for template in ("/admin/retention", "/admin/activity", "/admin/audit", "/groups/new")]
    assert hosts_run[V2]["classic_events"] == [list(e) for e in expected]
    assert hosts_run[CLASSIC]["classic_events"] == []


def test_classic_only_pages_redirect_to_the_vue_pages_on_the_vue_host_only(hosts_run):
    seen = hosts_run[V2]["user"]
    assert (seen["/groups/new"]["status"], seen["/groups/new"]["location"]) == (302, "/groups")
    assert seen["/sets/new"]["location"] == "/training-sets"
    classic_page = seen["/groups/new?view=classic"]
    assert classic_page["status"] == 200 and "<form" in classic_page["text"]
    assert hosts_run[CLASSIC]["user"]["/groups/new"]["status"] == 200


def test_error_pages_on_the_vue_host_are_standalone_and_lead_back_to_the_app(hosts_run):
    for who in ("user", "anon", "form"):
        page = hosts_run[V2]["errors"][who]
        assert page["status"] == 404 and page["type"].startswith("text/html"), who
        assert "Nie znaleziono" in page["text"] and 'href="/matches">Wróć do aplikacji</a>' in page["text"], who
        assert "prefers-color-scheme: dark" in page["text"] and "<link" not in page["text"], who
        assert "/static/" not in page["text"] and "view=classic" not in page["text"] and "/login" not in page["text"], who
    assert hosts_run[V2]["errors"]["json"]["type"].startswith("application/json")


def test_error_pages_on_the_classic_host_keep_the_classic_layout(hosts_run):
    for who in ("user", "anon"):
        page = hosts_run[CLASSIC]["errors"][who]
        assert page["status"] == 404 and "Nie znaleziono" in page["text"], who
        assert "Wróć do aplikacji" not in page["text"] and "/static/" in page["text"], who
    assert "Lista meczów" in hosts_run[CLASSIC]["errors"]["user"]["text"]
