"""Missing file links answer a standalone error page; the browser pages themselves are the Vue shell (tests/test_spa_fallback.py)."""
from datetime import timedelta

from app import config
from app.timeutil import utcnow

HTML = {"Accept": "text/html"}


def test_unknown_route_answers_a_plain_page_without_the_users_name_or_menu(make_client):
    client, user = make_client("coach", name="Cezary Trener")
    for path in ("/groups/1/coachs/file", "/no/such/file"):
        r = client.get(path, headers=HTML)
        assert r.status_code == 404 and "Nie ma takiej strony" in r.text
        assert "Cezary Trener" not in r.text and "Zaloguj się" not in r.text and "<nav" not in r.text
        assert 'href="/matches"' in r.text and r.headers["cache-control"] == "no-store"


def test_the_error_page_is_the_same_for_a_visitor_and_a_logged_in_user(make_client, anon_client):
    client, _ = make_client("coach", name="Cezary Trener")
    assert client.get("/no/such/file", headers=HTML).text == anon_client.get("/no/such/file", headers=HTML).text


def test_validation_errors_raised_before_auth_answer_the_same_plain_page(make_client):
    client, _ = make_client("coach", name="Cezary Trener")
    r = client.get("/videos/abc/download", headers=HTML)
    assert r.status_code == 422 and "Nieprawidłowe dane" in r.text and "Cezary Trener" not in r.text


def test_an_error_page_does_not_look_up_or_extend_the_session(make_client, db):
    from app.models import AuthSession
    client, _ = make_client("coach")
    soon = utcnow() + timedelta(days=1)  # a normal page would extend this one
    db.query(AuthSession).update({"expires_at": soon})
    db.commit()
    r = client.get("/no/such/file", headers=HTML)
    assert config.SESSION_COOKIE not in r.headers.get("set-cookie", "")
    db.expire_all()
    assert db.query(AuthSession).one().expires_at == soon


def test_json_clients_keep_getting_json_errors(client):
    r = client.get("/no/such/page", headers={"Accept": "application/json"})
    assert r.status_code == 404 and r.headers["content-type"].startswith("application/json") and "detail" in r.json()


def test_share_links_stay_the_same_plain_page_for_everyone(make_client, anon_client):
    client, _ = make_client("coach", name="Cezary Trener")
    logged_in = client.get("/s/nieistniejacy-kod/zip", headers=HTML)
    anonymous = anon_client.get("/s/nieistniejacy-kod/zip", headers=HTML)
    assert logged_in.status_code == anonymous.status_code == 404
    assert logged_in.text == anonymous.text and "Cezary Trener" not in logged_in.text
    assert "set-cookie" not in logged_in.headers
