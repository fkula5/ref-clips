"""The browser tab and home screen icons: public files at the root of the built frontend."""
from pathlib import Path

import pytest

from app import config

ROOT = Path(__file__).resolve().parents[1]
ICONS = {"favicon.ico": "image/x-icon", "favicon.svg": "image/svg+xml", "apple-touch-icon.png": "image/png"}


@pytest.mark.parametrize("name, media_type", ICONS.items())
def test_icon_is_public_and_not_replaced_by_the_shell(anon_client, name, media_type):
    built = Path(config.FRONTEND_DIST) / name
    built.write_bytes((ROOT / "frontend" / "public" / name).read_bytes())
    # Opening the file in a browser asks for text/html, which must not turn it into the application shell.
    response = anon_client.get(f"/{name}", headers={"Accept": "text/html,*/*"}, follow_redirects=False)
    assert response.status_code == 200
    assert response.headers["content-type"].startswith(media_type)
    assert response.content == built.read_bytes()


def test_the_page_links_the_icons():
    page = (ROOT / "frontend" / "index.html").read_text(encoding="utf-8")
    assert all(f'href="/{name}"' in page for name in ICONS)
