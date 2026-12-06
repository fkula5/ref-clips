from datetime import datetime, timedelta

import pytest

from app import config
from app.models import Clip
from app.pagination import paginate, parse_page
from app.storage import storage
from tests.helpers import make_match, make_ready_video, mark_periods
from tests.test_retention import ready

DONE = datetime(2026, 10, 29, 12, 0)


@pytest.mark.parametrize("total,requested,size,expected", [
    (0, 1, 25, (1, 1)),    # empty list: one empty page, not zero pages
    (25, 1, 25, (1, 1)),   # exact multiple does not add a page
    (26, 1, 25, (1, 2)),
    (50, 2, 25, (2, 2)),
    (50, 3, 25, (2, 2)),   # past the end: the last page
    (50, 999, 25, (2, 2)),
])
def test_page_is_clamped_to_the_existing_range(total, requested, size, expected):
    page = paginate(total, requested, size)
    assert (page.page, page.pages) == expected and page.offset == (expected[0] - 1) * size


@pytest.mark.parametrize("raw,expected", [("2", 2), ("0", 1), ("-4", 1), ("abc", 1), ("", 1), (None, 1), ("1e3", 1)])
def test_invalid_page_numbers_mean_the_first_page(raw, expected):
    assert parse_page(raw) == expected


@pytest.fixture()
def world(db, client, monkeypatch):
    """Five clips: three in an older match, two in a newer one, 2 per page."""
    monkeypatch.setattr(config, "CLIP_PAGE_SIZE", 2)
    old, new = make_match(db), make_match(db)
    clips = {}
    for match, name, times in ((old, "old", (10, 400, 410)), (new, "new", (20, 30))):
        video = mark_periods(db, make_ready_video(db, match), times=(0.0, 300.0, 600.0, 900.0))
        for i, t in enumerate(times, start=1):
            clips[f"{name}{i}"] = Clip(match_id=match.id, video_id=video.id, time_sec=t, status="cut",
                                       clip_path=f"clips/{name}{i}.mp4", described_at=DONE if i != 2 else None)
    db.add_all(clips.values())
    db.commit()
    for clip in clips.values():
        with storage.open_write(clip.clip_path) as fh:
            fh.write(b"x" * 100)
    return clips, old, new


def listed(client, url="/api/frontend/clips", **params):
    data = client.get(url, params=params).json()
    return [item["id"] for item in data["items"]], data


@pytest.mark.parametrize("params,pages", [
    ({}, [["new1", "new2"], ["old1", "old2"], ["old3"]]),
    ({"described": "1"}, [["new1", "old1"], ["old3"]]),
    ({"described": "0"}, [["new2", "old2"]]),  # exactly one full page: no second, empty one
    ({"period": "Q1"}, [["new1", "new2"], ["old1"]]),  # derived from the quarter markers
    ({"period": "Q2"}, [["old2", "old3"]]),
])
def test_clip_list_pages_keep_every_filter(client, world, params, pages):
    clips, *_ = world
    for number, names in enumerate(pages, start=1):
        ids, data = listed(client, **params, page=number)
        assert ids == [clips[n].id for n in names]
        assert (data["page"], data["pages"]) == (number, len(pages))
    assert listed(client, **params, page=len(pages) + 1)[0] == [clips[n].id for n in pages[-1]]


@pytest.mark.parametrize("page,expected", [("99", ["old3"]), ("0", ["new1", "new2"]), ("-1", ["new1", "new2"]),
                                           ("x", ["new1", "new2"])])
def test_clip_list_page_out_of_range_or_invalid(client, world, page, expected):
    ids, _ = listed(client, page=page)
    assert ids == [world[0][n].id for n in expected]


def test_empty_clip_list_has_one_empty_page(client, db):
    ids, data = listed(client, page=3)
    assert ids == [] and (data["page"], data["pages"], data["total"]) == (1, 1, 0)


def test_clip_page_neighbours_cross_the_list_page_boundary(client, world):
    clips, *_ = world

    def neighbours(clip, **params):
        data = client.get(f"/api/frontend/clips/{clip.id}", params=params).json()
        return [data["previous"] and data["previous"]["id"], data["next"] and data["next"]["id"]]

    # old2 ends page 2 of the list and old3 is alone on page 3, yet they are neighbours
    assert neighbours(clips["old2"]) == [clips["old1"].id, clips["old3"].id]
    assert neighbours(clips["old3"], described="1", page=3)[0] == clips["old1"].id


def test_sharing_selection_works_on_the_second_page(client, world):
    clips, *_ = world
    _, page2 = listed(client, page=2)
    assert {item["id"]: item["shareable"] for item in page2["items"]}[clips["old1"].id] is True
    ids = [clips["new1"].id, clips["old3"].id]  # one clip from the first page, one from the last
    r = client.post("/share-links", data={"clip_ids": ids, "days": "7"}, headers={"Accept": "application/json"})
    assert r.status_code == 201 and "/s/" in r.json()["url"]


def test_match_clip_tab_is_paginated_and_polls_its_own_page(client, db, world, monkeypatch):
    clips, old, _ = world

    def tab(**params):
        return client.get(f"/api/frontend/matches/{old.id}", params=params).json()["clips"]

    filtered = tab(described="1")
    assert (filtered["total"], filtered["page"], filtered["pages"]) == (2, 1, 1)
    assert (filtered["all_total"], filtered["undescribed"]) == (3, 1)
    second = tab(page=2)
    assert (second["page"], second["pages"]) == (2, 2) and [i["id"] for i in second["items"]] == [clips["old3"].id]
    clips["old3"].status = "queued"
    db.commit()
    monkeypatch.setattr(config, "CLIP_PAGE_SIZE", 1)
    path = f"/api/frontend/matches/{old.id}"
    assert client.get(path, params={"page": 2, "described": "1"}).json()["pending"] is True
    assert client.get(path, params={"page": 1, "described": "1"}).json()["pending"] is False


def test_retention_video_list_pages_by_deadline(client, db, monkeypatch):
    monkeypatch.setattr(config, "VIDEO_PAGE_SIZE", 2)
    soon, later, none = ready(db, expires_in_days=2), ready(db, expires_in_days=9), ready(db)
    none.expires_at = None
    db.commit()

    def shown(**params):
        data = client.get("/admin/retention", params=params, headers={"Accept": "application/json"}).json()
        return [item["id"] for item in data["items"]], data

    ids, data = shown()
    assert ids == [soon.id, later.id] and data["total"] == 3
    ids, data = shown(page=2)
    assert ids == [none.id] and (data["page"], data["pages"]) == (2, 2)
    assert shown(page=50)[0] == [none.id]
