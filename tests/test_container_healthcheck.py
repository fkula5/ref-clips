"""The container and deploy health checks must hit an address the app answers with 200 (a 404 there blocks every deploy)."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CHECK = re.compile(r"Request\('http://127\.0\.0\.1:8000(?P<path>/[^']*)', headers=\{'Accept': '(?P<accept>[^']+)'\}\)")


def test_the_container_health_checks_hit_a_page_that_answers(anon_client):
    for name in ("Dockerfile", "compose.yaml"):
        match = CHECK.search((ROOT / name).read_text(encoding="utf-8"))
        assert match, name
        response = anon_client.get(match["path"], headers={"Accept": match["accept"]}, follow_redirects=False)
        assert response.status_code == 200, (name, response.status_code)


def test_the_deploy_script_checks_the_same_page(anon_client):
    script = (ROOT / "deploy" / "deploy.sh").read_text(encoding="utf-8")
    assert "-H 'Accept: text/html'" in script and '"$URL/auth/login"' in script
    assert anon_client.get("/auth/login", headers={"Accept": "text/html"}, follow_redirects=False).status_code == 200
