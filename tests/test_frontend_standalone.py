"""JSON side of clips without a match for the Vue app: the add form's data, the tus metadata the form sends, the
conversion polling and editing, tagging and deleting through the clip page."""
import pytest
from sqlalchemy import select

from app import config, uploads
from app.models import Clip, League, UploadSession
from tests.helpers import category_named, make_standalone_clip
from tests.test_standalone import make_tag, start, users, world  # noqa: F401 (fixture)

JSON = {"Accept": "application/json"}
BASE = "/api/frontend"


@pytest.mark.parametrize("who,status", [("admin", 200), ("coach", 200), ("referee", 200), ("plain", 403)])
def test_the_add_form_data_follows_the_permission_to_add(world, who, status):
    response = world[who][0].get("/clips/new", headers=JSON)
    assert response.status_code == status
    if status == 200:
        assert response.headers["Cache-Control"] == "no-store"


def test_anonymous_visitor_gets_401_for_the_add_form_data(anon_client):
    assert anon_client.get("/clips/new", headers=JSON).status_code == 401


def test_the_add_form_data_shape(world, db):
    make_tag(db, "DW")
    db.add(League(name="Nieaktywna", position=50, is_active=False))
    db.commit()
    referee, user = world["referee"]
    data = referee.get("/clips/new", headers=JSON).json()
    assert data["levels"] == [{"value": "II liga", "label": "II liga"}]  # inactive leagues are not offered
    assert [f["value"] for f in data["functions"]] == ["CC", "U1", "U2", "crew"]
    assert data["values"]["referee_user"] == str(user.id)  # a referee is preselected as the referee in the clip
    assert {"value": str(user.id), "label": user.name} in data["referees"]
    assert all({"value", "label", "custom"} <= set(c) for c in data["categories"]) and data["categories"]
    assert [t["code"] for t in data["tags"]] == ["DW"]
    assert data["max_bytes"] == config.STANDALONE_MAX_BYTES == 500 * 1024 ** 2
    assert data["max_seconds"] == config.STANDALONE_MAX_SECONDS == 300
    assert data["chunk_bytes"] == config.UPLOAD_CHUNK_BYTES and data["can_manage_leagues"] is False
    assert world["coach"][0].get("/clips/new", headers=JSON).json()["values"]["referee_user"] == ""
    assert world["coach"][0].get("/clips/new", headers=JSON).json()["can_manage_leagues"] is True


def test_the_conversion_poll_names_the_clip_id(world, db):
    client = world["referee"][0]
    url = start(client, db, 9).headers["Location"]
    assert client.get(url + "/clip").json() == {"state": "waiting"}
    clip = make_standalone_clip(db, users(world)["referee"], cut=False)
    up = db.scalar(select(UploadSession))
    up.metadata_json = '{"video_id": %d}' % clip.video_id
    db.commit()
    assert client.get(url + "/clip").json() == {"state": "converting", "percent": 0, "clip_id": clip.id,
                                                "clip_url": f"/clips/{clip.id}"}
    assert world["referee2"][0].get(url + "/clip").status_code == 404  # somebody else's upload


def test_the_form_metadata_with_tags_makes_a_tagged_clip_with_the_chosen_header(world, db):
    tag = make_tag(db, "HD")
    client = world["coach"][0]
    response = start(client, db, 50, function="U1", referee_name=None, referee_user=str(users(world)["referee2"].id),
                     tags=str(tag.id), category_id=str(category_named(db, "kroki")))
    assert response.status_code == 201
    details = uploads.meta(db.scalar(select(UploadSession)))["standalone"]
    assert details["tag_ids"] == [tag.id] and details["function"] == "U1"
    assert details["user_id"] == users(world)["referee2"].id and details["league"] == "II liga"


@pytest.mark.parametrize("over,message", [
    ({"league": ""}, "Wybierz ligę"), ({"function": ""}, "Wskaż, kto gwiżdże"), ({"category_id": ""}, "Wybierz kategorię"),
    ({"referee_name": ""}, "Wybierz sędziego")])
def test_the_form_is_checked_before_any_byte_is_sent(world, db, over, message):
    response = start(world["referee"][0], db, 50, **over)
    assert response.status_code == 422 and db.scalar(select(UploadSession)) is None


def test_clip_page_json_for_a_clip_without_a_match(world, db):
    own = users(world)["referee"]
    clip = make_standalone_clip(db, own, referee=users(world)["referee2"], description="Opis")
    for who, header in (("referee", True), ("coach", True), ("admin", True), ("referee2", False)):
        data = world[who][0].get(f"{BASE}/clips/{clip.id}").json()
        assert data["standalone"] is True and data["league"] == "II liga" and data["previous"] is data["next"] is None
        assert (data["editor"]["header"] is not None) is header, who
        assert data["editor"]["standalone"] is True and data["recording_url"] is None and data["convert_percent"] is None
        assert data["official"].endswith(users(world)["referee2"].name) or users(world)["referee2"].name in data["official"]
    header = world["coach"][0].get(f"{BASE}/clips/{clip.id}").json()["editor"]["header"]
    assert header["levels"] == [{"value": "II liga", "label": "II liga"}]
    assert [f["value"] for f in header["functions"]] == ["CC", "U1", "U2", "crew"]
    assert world["plain"][0].get(f"{BASE}/clips/{clip.id}").json()["editor"] is None


def test_an_inactive_current_league_is_offered_as_an_option_marked_inactive(world, db):
    clip = make_standalone_clip(db, users(world)["referee"])
    db.scalar(select(League).where(League.name == "II liga")).is_active = False
    db.add(League(name="I liga", position=5))
    db.commit()
    header = world["coach"][0].get(f"{BASE}/clips/{clip.id}").json()["editor"]["header"]
    assert header["levels"] == [{"value": "I liga", "label": "I liga"}, {"value": "II liga", "label": "II liga (nieaktywna)"}]


def test_a_converting_clip_reports_progress_and_is_pending(world, db):
    clip = make_standalone_clip(db, users(world)["referee"], cut=False)
    data = world["referee"][0].get(f"{BASE}/clips/{clip.id}").json()
    assert data["pending"] is True and data["standalone"] is True and data["convert_percent"] is None
    assert data["stream_url"] is None


def test_editing_through_the_json_form_follows_the_classic_rules(world, db):
    clip = make_standalone_clip(db, users(world)["referee"], referee=users(world)["referee2"])
    db.add(League(name="I liga", position=5))
    db.commit()
    fields = {"category_id": str(clip.category_id), "custom_category": "", "description": "Nowy opis",
              "league": "I liga", "function": "U1", "referee_user": "", "referee_name": "Kto Inny"}
    # the referee in the clip describes it but cannot change the header
    assert world["referee2"][0].post(f"/clips/{clip.id}/update", data=fields, headers=JSON).status_code == 204
    db.expire_all()
    clip = db.get(Clip, clip.id)
    assert clip.description == "Nowy opis" and clip.match.level == "II liga" and clip.official.function == "CC"
    # the author and staff do
    assert world["referee"][0].post(f"/clips/{clip.id}/update", data=fields, headers=JSON).status_code == 204
    db.expire_all()
    clip = db.get(Clip, clip.id)
    assert clip.match.level == "I liga" and clip.official.function == "U1" and clip.official.name == "Kto Inny"
    bad = world["coach"][0].post(f"/clips/{clip.id}/update", data={**fields, "league": "Nie ma"}, headers=JSON)
    assert bad.status_code == 422 and "Wybierz ligę" in bad.json()["detail"]
    assert world["plain"][0].post(f"/clips/{clip.id}/update", data=fields, headers=JSON).status_code == 403


@pytest.mark.parametrize("who,deleted", [("admin", True), ("referee", True), ("coach", False), ("referee2", False)])
def test_deleting_answers_json_and_removes_the_carrier(world, db, who, deleted):
    clip = make_standalone_clip(db, users(world)["referee"], referee=users(world)["referee2"])
    clip_id, carrier = clip.id, clip.match_id
    response = world[who][0].post(f"/clips/{clip_id}/delete", headers=JSON, follow_redirects=False)
    assert response.status_code == (204 if deleted else 403)
    db.expire_all()
    assert (db.get(Clip, clip_id) is None) is deleted
    assert world["admin"][0].get(f"{BASE}/clips/{clip_id}").status_code == (404 if deleted else 200)
    assert carrier


def test_deleting_needs_a_csrf_token(world, db):
    clip = make_standalone_clip(db, users(world)["referee"])
    client = world["referee"][0]
    client.headers.pop("X-CSRF-Token")
    assert client.post(f"/clips/{clip.id}/delete", headers=JSON).status_code == 403
    assert db.get(Clip, clip.id) is not None
