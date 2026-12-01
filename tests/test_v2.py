import io
import zipfile

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from starlette.exceptions import HTTPException

from app import config, services
from app.auth import PROTECTED
from app.main import app, http_error
from app.models import Clip, Job, PeriodMark
from app.routers import clips_v2, videos
from app.storage import storage
from tests.conftest import login_client
from tests.helpers import make_match, make_ready_video, make_user


@pytest.fixture()
def v2_client(db):
    app = FastAPI()
    app.include_router(clips_v2.router, dependencies=PROTECTED)
    app.add_exception_handler(HTTPException, http_error)
    base = login_client(db, make_user(db, ["admin"], email="v2@example.com"))
    client = TestClient(app)
    client.cookies.set(config.SESSION_COOKIE, base.cookies.get(config.SESSION_COOKIE))
    client.headers.update(base.headers)
    return client


def make_clip(db, video, time_sec=100):
    clip = Clip(match_id=video.match_id, video_id=video.id, time_sec=time_sec)
    db.add(clip)
    db.commit()
    return clip


def test_adjust_clip_requeues_cut(v2_client, db):
    clip = make_clip(db, make_ready_video(db, make_match(db)))
    r = v2_client.post(f"/clips/{clip.id}/adjust", data={"start": "1:30", "end": "1:50"}, follow_redirects=False)
    assert r.status_code == 303
    db.refresh(clip)
    assert (clip.margin_before, clip.margin_after) == (10, 10)
    v2_client.post(f"/clips/{clip.id}/adjust", data={"start": "85", "end": "2:00"})
    db.refresh(clip)
    assert (clip.margin_before, clip.margin_after) == (15, 20)
    assert len(db.scalars(select(Job).where(Job.type == "cut", Job.status == "pending")).all()) == 1
    assert v2_client.post(f"/clips/{clip.id}/adjust", data={"start": "2:00", "end": "2:10"}).status_code == 422


def test_zip_export(v2_client, db):
    video = make_ready_video(db, make_match(db))
    video.marks.append(PeriodMark(period="Q1", time_sec=0))
    db.commit()
    ids = []
    for t in (100, 100):
        clip = make_clip(db, video, t)
        clip.clip_path, clip.status = f"clips/{clip.id}_v1.mp4", "cut"
        clip.official_id = video.match.official("CC").id
        with storage.open_write(clip.clip_path) as fh:
            fh.write(b"clip%d" % clip.id)
        ids.append(clip.id)
    db.commit()
    z = v2_client.get("/clips/export.zip", params={"match_id": video.match_id})
    assert z.status_code == 200
    with zipfile.ZipFile(io.BytesIO(z.content)) as zf:
        assert sorted(zf.namelist()) == ["II-liga_Kowalski.mp4", "II-liga_Kowalski_2.mp4", "opisy.csv"]
        csv_text = zf.read("opisy.csv").decode("utf-8-sig")
        assert "Filip Kowalski" in csv_text and "Q1" in csv_text and csv_text.startswith("plik;")
    assert v2_client.get("/clips/export.zip", params={"ids": [9999]}).status_code == 404


def test_export_names_carry_the_tag_codes(v2_client, db):
    from app import tags

    video = make_ready_video(db, make_match(db))
    dw, hd = tags.create(db, "DW", "Double whistle"), tags.create(db, "HD", "Help defender")
    for i, chosen in enumerate(([hd, dw], [])):
        clip = Clip(match_id=video.match_id, video_id=video.id, time_sec=10 * (i + 1), status="cut",
                    clip_path=f"clips/tagged{i}.mp4", official_id=video.match.official("CC").id, tags=chosen)
        db.add(clip)
        with storage.open_write(clip.clip_path) as fh:
            fh.write(b"clip")
    db.commit()
    z = v2_client.get("/clips/export.zip", params={"match_id": video.match_id})
    with zipfile.ZipFile(io.BytesIO(z.content)) as zf:
        assert sorted(zf.namelist()) == ["II-liga_Kowalski.mp4", "II-liga_Kowalski_DW-HD.mp4", "opisy.csv"]


# --- arbitrary clip ranges (Vue interface): mounted only with REFCLIPS_V2_FEATURES -----------------

@pytest.fixture()
def range_app():
    app = FastAPI()
    app.include_router(videos.v2_router, dependencies=PROTECTED)
    app.add_exception_handler(HTTPException, http_error)
    return app


def range_client(app, base):
    client = TestClient(app)
    client.cookies.set(config.SESSION_COOKIE, base.cookies.get(config.SESSION_COOKIE))
    client.headers.update(base.headers)
    return client


def test_cut_and_adjust_recording_range(db, make_client, range_app, monkeypatch):
    monkeypatch.setattr(config, "ENABLE_V2_FEATURES", True)
    owner_base, referee = make_client("referee")
    visitor_base, _ = make_client("referee")
    owner, visitor = range_client(range_app, owner_base), range_client(range_app, visitor_base)
    match = make_match(db, officials=(("CC", referee), ("U1", "Kasia Żółć")), created_by=referee)
    recording = make_ready_video(db, match)
    path = f"/api/videos/{recording.id}/clips"
    assert visitor.post(path, json={"start": 4.25, "end": 9.75}).status_code == 403
    assert owner.post(path, json={"start": 9, "end": 4}).status_code == 422

    response = owner.post(path, json={"start": 4.25, "end": 9.75})
    assert response.status_code == 201
    assert response.json()["can_range"] is True
    clip = db.get(Clip, response.json()["clip_id"])
    assert services.clip_range(clip) == (4.25, 9.75)
    assert clip.status == "queued"
    assert owner.post(path, json={"start": 20, "end": 30}).status_code == 429  # same author within a second

    edit = f"/api/clips/{clip.id}/range"
    detail = f"/api/frontend/clips/{clip.id}"
    assert visitor_base.get(detail).json()["adjust"] is None
    assert visitor.post(edit, json={"start": 3.5, "end": 10.25}).status_code == 403
    assert owner.post(edit, json={"start": 7.5, "end": 10.25}).status_code == 422
    assert owner.post(edit, json={"start": 3.5, "end": 10.25}).status_code == 204
    db.refresh(clip)
    assert services.clip_range(clip) == (3.5, 10.25)
    assert owner_base.get(detail).json()["adjust"]["start"] == 3.5


@pytest.mark.filterwarnings("ignore:Duplicate Operation ID")
def test_range_endpoints_and_adjust_are_off_without_the_flag(db, make_client):
    assert config.ENABLE_V2_FEATURES is False
    client, referee = make_client("referee")
    match = make_match(db, officials=(("CC", referee), ("U1", "Kasia Żółć")), created_by=referee)
    recording = make_ready_video(db, match)
    clip = Clip(match_id=match.id, video_id=recording.id, time_sec=60, author_id=referee.id)
    db.add(clip)
    db.commit()
    assert client.post(f"/api/videos/{recording.id}/clips", json={"start": 4, "end": 9}).status_code in (404, 405)
    assert client.post(f"/api/clips/{clip.id}/range", json={"start": 50, "end": 70}).status_code in (404, 405)
    assert client.get(f"/api/frontend/clips/{clip.id}").json()["adjust"] is None
    state = client.get(f"/api/videos/{recording.id}/state").json()
    assert state["can_clip"] is True and state["can_range"] is False
    assert db.query(Clip).count() == 1
    paths = app.openapi()["paths"]
    assert "/api/videos/{video_id}/clips" not in paths and "/api/clips/{clip_id}/range" not in paths
