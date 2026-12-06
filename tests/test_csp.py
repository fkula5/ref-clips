from fastapi.testclient import TestClient

from app.csp import PDF_POLICY, POLICY, ContentSecurityPolicyMiddleware
from tests.helpers import JSON, make_match, make_ready_video

HTML = {"Accept": "text/html"}


def directives(policy):
    return dict(part.split(" ", 1) if " " in part else (part, "") for part in policy.split("; "))


def test_policy_is_strict_where_it_matters():
    d = directives(POLICY)
    assert d["default-src"] == "'self'" and d["script-src"] == "'self'"
    assert "'unsafe-inline'" not in d["script-src"] and "'unsafe-eval'" not in POLICY
    assert d["object-src"] == "'none'" and d["base-uri"] == "'none'" and d["frame-ancestors"] == "'self'"
    assert directives(PDF_POLICY)["object-src"] == "'self'"


def test_the_shell_carries_the_policy(anon_client):
    r = anon_client.get("/auth/login", headers=HTML)
    assert r.status_code == 200 and "id='app'" in r.text
    assert r.headers["content-security-policy"] == POLICY


def test_an_api_response_carries_the_policy(client):
    r = client.get("/api/frontend/csrf", headers=JSON)
    assert r.status_code == 200
    assert r.headers["content-security-policy"] == POLICY


def test_the_standalone_error_page_carries_the_policy(anon_client):
    # A file-shaped path: other unknown paths get the Vue shell and its own not-found page.
    r = anon_client.get("/no/such/file", headers=HTML)
    assert r.status_code == 404 and "Nie ma takiej strony" in r.text
    assert r.headers["content-security-policy"] == POLICY
    assert "<script" not in r.text


def test_the_share_message_page_has_no_inline_script(anon_client):
    r = anon_client.get("/s/nieistniejacy-kod/zip", headers=HTML)
    assert r.status_code == 404
    assert r.headers["content-security-policy"] == POLICY
    assert "<script" not in r.text


def test_a_file_download_carries_the_policy(db, make_client):
    client, user = make_client("coach")
    match = make_match(db, created_by=user)
    video = make_ready_video(db, match, content=b"fakevideo-bytes")
    video.proxy_bytes = 15
    db.commit()
    r = client.get(f"/videos/{video.id}/download")
    assert r.status_code == 200
    assert r.headers["content-security-policy"] == POLICY


def test_a_pdf_keeps_the_plugin_allowed_and_a_route_may_set_its_own_policy():
    async def app(scope, receive, send):
        kind = scope["path"].strip("/")
        headers = [(b"content-type", b"application/pdf" if kind == "pdf" else b"text/plain")]
        if kind == "own":
            headers.append((b"content-security-policy", b"default-src 'none'"))
        await send({"type": "http.response.start", "status": 200, "headers": headers})
        await send({"type": "http.response.body", "body": b"x"})

    client = TestClient(ContentSecurityPolicyMiddleware(app))
    assert client.get("/pdf").headers["content-security-policy"] == PDF_POLICY
    assert client.get("/own").headers["content-security-policy"] == "default-src 'none'"
