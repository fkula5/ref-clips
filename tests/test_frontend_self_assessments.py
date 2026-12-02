"""The self-assessment screens of the Vue app, with the sheet for a match outside the system: the entry point
(`GET /self-assessments/new`), the list and the sheet JSON, who may do what, and the ZIP rule.
"""
import pytest

from app.models import SelfAssessment
from app.timeutil import local
from tests.test_self_assessments import (ANSWERS, HEADER, add_manual_rows, complete_standalone, edit, new_standalone, open_sheet,
                                         open_zip, submit, w)  # noqa: F401 (fixture)

JSON = {"Accept": "application/json"}


@pytest.mark.parametrize("who,status", [("ref", 200), ("outsider", 200), ("coach", 403), ("admin", 403)])
def test_the_new_standalone_entry_point_follows_the_permission_to_create(w, who, status):
    response = w.c[who].get("/self-assessments/new", headers=JSON)
    assert response.status_code == status
    if status == 200:
        assert response.json() == {"can_create": True} and response.headers["Cache-Control"] == "no-store"
    assert w.db.query(SelfAssessment).count() == 0  # looking never starts a draft, however often it is reloaded


def test_the_new_entry_point_needs_a_session(anon_client):
    assert anon_client.get("/self-assessments/new", headers=JSON).status_code == 401


def test_the_classic_address_leads_back_to_the_list_instead_of_creating(w):
    r = w.c["ref"].get("/self-assessments/new", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/self-assessments"
    assert w.db.query(SelfAssessment).count() == 0


def test_creating_over_json_needs_the_role_and_a_csrf_token(w):
    for who in ("coach", "admin"):
        assert w.c[who].post("/self-assessments/new", headers=JSON).status_code == 403
    client = w.c["ref"]
    token = client.headers.pop("X-CSRF-Token")
    assert client.post("/self-assessments/new", headers=JSON).status_code == 403
    client.headers["X-CSRF-Token"] = token
    created = client.post("/self-assessments/new", headers=JSON)
    assert created.status_code == 200 and created.json()["editing"] is True
    assert w.db.query(SelfAssessment).count() == 1


def test_list_json_marks_standalone_sheets_and_tells_staff_from_referees(w):
    standalone = complete_standalone(w)
    in_system = open_sheet(w, "ref")
    data = w.c["ref"].get("/self-assessments", headers=JSON).json()
    assert data["staff"] is False and data["can_create"] is True and data["submitted"] == []
    rows = {row["id"]: row for row in data["mine"]}
    assert rows[standalone]["standalone"] is True and rows[standalone]["level"] == HEADER["league"]
    assert rows[standalone]["match_id"] is None and rows[standalone]["published"] is False
    assert rows[in_system]["standalone"] is False and rows[in_system]["level"] == w.match.level
    assert rows[in_system]["date"] == local(sheet_updated(w, in_system), "%d.%m.%Y %H:%M")
    submit(w, standalone)
    staff = w.c["coach"].get("/self-assessments", headers=JSON).json()
    assert staff["staff"] is True and staff["can_create"] is False
    (done,) = staff["submitted"]
    assert done["id"] == standalone and done["standalone"] is True and done["author"] == "Osoba ref"
    assert done["published"] is True and done["date"] == local(w.db.get(SelfAssessment, standalone).submitted_at, "%d.%m.%Y %H:%M")
    assert all(row["id"] != in_system for row in staff["submitted"])  # drafts of others stay hidden


def sheet_updated(w, sa_id):
    w.db.expire_all()
    return w.db.get(SelfAssessment, sa_id).updated_at


def test_sheet_json_for_the_author_the_staff_and_strangers(w):
    sa_id = new_standalone(w)
    add_manual_rows(w, sa_id)
    edit(w, "ref", sa_id, **HEADER, **ANSWERS)
    mine = w.c["ref"].get(f"/self-assessments/{sa_id}/edit", headers=JSON).json()
    assert mine["mine"] is True and mine["standalone"] is True and mine["can_edit"] is True and mine["can_delete"] is True
    assert mine["submitted_at"] == "" and mine["header"]["main_referee"] == "Jan Kowalski"
    assert {"league", "home_team", "away_team", "main_referee", "assistant_referees"} <= {f["key"] for f in mine["header_fields"]}
    assert mine["available"] == [] and len(mine["rows"]) == 3 and all(r["manual"] and not r["deleted"] for r in mine["rows"])
    assert w.c["ref"].get(f"/self-assessments/{sa_id}", headers=JSON).status_code == 200
    # a draft is invisible to everybody else, even to staff: 404, never 403
    for who in ("coach", "admin", "outsider", "ref2"):
        assert w.c[who].get(f"/self-assessments/{sa_id}", headers=JSON).status_code == 404, who
    assert w.c["outsider"].get(f"/self-assessments/{sa_id}/edit", headers=JSON).status_code == 404
    submit(w, sa_id)
    staff = w.c["coach"].get(f"/self-assessments/{sa_id}", headers=JSON).json()
    assert staff["mine"] is False and staff["published"] is True and staff["can_edit"] is False and staff["can_reopen"] is False
    assert staff["submitted_at"] and staff["rows"][0]["manual"] is True
    assert w.c["coach"].get(f"/self-assessments/{sa_id}/edit", headers=JSON).status_code == 403
    assert w.c["admin"].get(f"/self-assessments/{sa_id}", headers=JSON).json()["can_reopen"] is True
    assert w.c["admin"].get(f"/self-assessments/{sa_id}", headers=JSON).json()["mine"] is False


def test_a_reopened_sheet_keeps_the_date_of_the_earlier_submission(w):
    sa_id = complete_standalone(w)
    submit(w, sa_id)
    assert w.c["admin"].post(f"/self-assessments/{sa_id}/reopen", headers=JSON).json() == {"id": sa_id, "editing": False}
    draft = w.c["ref"].get(f"/self-assessments/{sa_id}/edit", headers=JSON).json()
    assert draft["published"] is False and draft["submitted_at"] != ""  # "przywrócona do edycji" needs it


def test_a_row_of_a_deleted_clip_is_flagged(w):
    sa_id = open_sheet(w)
    edit(w, "ref", sa_id, f"add:{w.clips[0].id}")
    w.db.delete(w.clips[0])
    w.db.commit()
    rows = w.c["ref"].get(f"/self-assessments/{sa_id}/edit", headers=JSON).json()["rows"]
    assert [r["deleted"] for r in rows] == [True] and rows[0]["clip_id"] is None and rows[0]["manual"] is False


def test_standalone_save_errors_are_json_and_the_draft_survives(w):
    sa_id = new_standalone(w)
    incomplete = w.c["ref"].post(f"/self-assessments/{sa_id}/edit", data={"action": "submit", "league": "Liga"}, headers=JSON)
    assert incomplete.status_code == 422 and "detail" in incomplete.json()
    assert w.db.get(SelfAssessment, sa_id).status == "draft"
    for who in ("coach", "outsider"):
        assert w.c[who].post(f"/self-assessments/{sa_id}/edit", data={"action": "save"}, headers=JSON).status_code in (403, 404)


def test_the_zip_exists_only_for_a_submitted_sheet_and_a_standalone_one_has_no_clips(w):
    sa_id = complete_standalone(w)
    draft = w.c["ref"].get(f"/self-assessments/{sa_id}/zip", headers=JSON)
    assert draft.status_code == 409 and "po wysłaniu" in draft.json()["detail"]
    assert w.c["coach"].get(f"/self-assessments/{sa_id}/zip", headers=JSON).status_code == 404  # a draft is hidden
    submit(w, sa_id)
    archive = open_zip(w.c["coach"].get(f"/self-assessments/{sa_id}/zip"))
    assert any(name.endswith(".pdf") for name in archive.namelist())
    assert w.c["ref"].get(f"/self-assessments/{sa_id}/pdf").headers["content-type"] == "application/pdf"
    assert w.c["outsider"].get(f"/self-assessments/{sa_id}/zip", headers=JSON).status_code == 404


def test_deleting_a_standalone_draft_answers_json_and_only_for_the_author(w):
    sa_id = new_standalone(w)
    assert w.c["coach"].post(f"/self-assessments/{sa_id}/delete", headers=JSON).status_code == 404
    assert w.c["ref"].post(f"/self-assessments/{sa_id}/delete", headers=JSON).json() == {"deleted": True}
    assert w.db.query(SelfAssessment).count() == 0
