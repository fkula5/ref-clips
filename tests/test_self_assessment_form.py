"""The self-assessment sheet belongs to chosen organizations. In one without it nobody starts a sheet and the ones
already there can only be read and downloaded.
"""
import pytest
from sqlalchemy import select

from app import self_assessment_pdf, self_assessments
from app.models import DEFAULT_WORKSPACE_ID, AuditEvent, SelfAssessment, Workspace
from tests.helpers import join, make_match
from tests.test_self_assessments import (complete, complete_standalone, edit, form_of, get, new_standalone,
                                         open_sheet, post, sheet, submit, w)  # noqa: F401 (fixture)

A, B = DEFAULT_WORKSPACE_ID, 2
JSON = {"Accept": "application/json"}
REFUSAL = self_assessments.NO_FORM_MESSAGE


def set_form(db, on: bool, workspace_id: int = A) -> None:
    db.get(Workspace, workspace_id).self_assessment_form = on
    db.commit()


def snapshot(db, sa_id):
    db.expire_all()
    sa = db.get(SelfAssessment, sa_id)
    return (sa.status, sa.opinion, sa.updated_at, sa.submitted_at, sa.workspace_id,
            [(r.id, r.position, r.description, r.name_label) for r in sa.rows])


def refused(response):
    assert (response.status_code, response.json()["detail"]) == (403, REFUSAL), response.text


def session_user(client):
    return client.get("/api/frontend/session").json()["user"]


def test_a_new_organization_has_no_form(db, admin):
    created = admin[0].post("/admin/workspaces", data={"name": "Nowa"}, headers=JSON)
    assert created.status_code == 201
    assert db.get(Workspace, created.json()["id"]).self_assessment_form is False


def test_without_the_form_nobody_starts_a_sheet(w):
    admin = w.u["admin"]
    admin.set_member_roles(A, {"referee"})
    w.db.commit()
    own_match = make_match(w.db, officials=(("CC", admin), ("U1", "Ktoś")))
    set_form(w.db, False)
    for who, match in (("ref", w.match), ("admin", own_match)):
        refused(w.c[who].post(f"/matches/{match.id}/self-assessments", headers=JSON))
        refused(w.c[who].post("/self-assessments/new", headers=JSON))
        refused(w.c[who].get("/self-assessments/new", headers=JSON))
    assert w.db.query(SelfAssessment).count() == 0
    # Who may not start one anyway is told that, as before.
    r = w.c["coach"].post("/self-assessments/new", headers=JSON)
    assert r.status_code == 403 and r.json()["detail"] != REFUSAL


@pytest.mark.parametrize("make", [complete_standalone, lambda w: complete_match_sheet(w)],
                         ids=["standalone", "match"])
def test_without_the_form_sheets_are_read_only(w, monkeypatch, make):
    monkeypatch.setattr(self_assessment_pdf, "render_pdf", lambda sa: b"%PDF-1.4")
    draft = make(w)
    set_form(w.db, False)
    before = snapshot(w.db, draft)
    row = before[5][0][0]
    for action in ("save", "submit", "manual", f"remove:{row}", f"down:{row}", "add:1"):
        refused(edit(w, "ref", draft, action, expect=(403,), opinion="Zmienione"))
    refused(w.c["ref"].post(f"/self-assessments/{draft}/delete", headers=JSON))
    assert snapshot(w.db, draft) == before

    data = form_of(w, "ref", draft)  # reading the editor's data is not a change
    assert data["form"] is False and not data["can_edit"] and not data["can_delete"]
    assert data["available"] == [] and data["league_names"] == []
    assert get(w, "ref", f"/self-assessments/{draft}")["values"]["opinion"] == before[1]
    assert w.c["ref"].get(f"/self-assessments/{draft}/pdf").status_code == 200


def complete_match_sheet(w):
    sa_id = open_sheet(w)
    complete(w, sa_id)
    return sa_id


def test_without_the_form_a_submitted_sheet_stays_downloadable_and_is_not_reopened(w, monkeypatch):
    monkeypatch.setattr(self_assessment_pdf, "render_pdf", lambda sa: b"%PDF-1.4")
    sa_id = complete_standalone(w)
    submit(w, sa_id)
    set_form(w.db, False)
    before = snapshot(w.db, sa_id)
    refused(w.c["admin"].post(f"/self-assessments/{sa_id}/reopen", headers=JSON))
    assert snapshot(w.db, sa_id) == before
    for who in ("ref", "coach", "admin"):
        data = get(w, who, f"/self-assessments/{sa_id}")
        assert not (data["can_edit"] or data["can_delete"] or data["can_reopen"])
        for kind in ("pdf", "zip"):
            assert w.c[who].get(f"/self-assessments/{sa_id}/{kind}").status_code == 200, (who, kind)


def test_without_the_form_a_hidden_sheet_still_looks_missing(w):
    draft = new_standalone(w)
    set_form(w.db, False)
    for who in ("coach", "admin", "outsider"):
        for action in ("edit", "delete", "reopen"):
            r = w.c[who].post(f"/self-assessments/{draft}/{action}", headers=JSON)
            assert r.status_code == 404 and REFUSAL not in r.text, (who, action)
    set_form(w.db, True)
    submit_ready = complete_standalone(w)
    submit(w, submit_ready)
    set_form(w.db, False)
    r = w.c["coach"].post(f"/self-assessments/{submit_ready}/edit", headers=JSON)
    assert r.status_code == 403 and r.json()["detail"] != REFUSAL


def test_a_match_sheet_follows_the_match_and_a_standalone_one_the_current_organization(w):
    ref, db = w.u["ref"], w.db
    db.add(Workspace(id=B, name="Inna"))
    db.commit()
    join(db, ref, A, B)
    there = make_match(db, officials=(("CC", ref), ("U1", "Ktoś")))
    there.workspace_id = B
    db.commit()
    client = w.c["ref"]

    def select_workspace(workspace_id):
        assert client.post("/api/frontend/session/workspace",
                           data={"workspace_id": str(workspace_id)}).status_code == 200

    select_workspace(B)
    refused(client.post(f"/matches/{there.id}/self-assessments", headers=JSON))
    set_form(db, False, A)
    set_form(db, True, B)
    made = client.post(f"/matches/{there.id}/self-assessments", headers=JSON)
    assert made.status_code == 200 and db.get(SelfAssessment, made.json()["id"]).workspace_id == B
    select_workspace(A)
    refused(client.post("/self-assessments/new", headers=JSON))
    refused(client.post(f"/matches/{w.match.id}/self-assessments", headers=JSON))
    select_workspace(B)
    loose = client.post("/self-assessments/new", headers=JSON).json()["id"]
    assert db.get(SelfAssessment, loose).workspace_id == B


def test_the_screens_offer_the_sheet_only_where_it_is_in_use(w):
    set_form(w.db, False)
    for who in ("ref", "coach", "admin"):
        assert session_user(w.c[who])["can_see_self_assessments"] is False, who
        assert get(w, who, "/self-assessments")["form"] is False
    assert get(w, "ref", "/self-assessments")["can_create"] is False
    documents = get(w, "ref", f"/api/frontend/matches/{w.match.id}")["documents"]
    assert documents["can_start_assessment"] is False and documents["assessments"] == []

    set_form(w.db, True)
    assert all(session_user(w.c[who])["can_see_self_assessments"] for who in ("ref", "coach", "admin"))
    draft = open_sheet(w)
    set_form(w.db, False)
    # The menu leads to the list only for those who have something to see there: a draft is its author's alone.
    assert session_user(w.c["ref"])["can_see_self_assessments"] is True
    assert session_user(w.c["coach"])["can_see_self_assessments"] is False
    assert session_user(w.c["outsider"])["can_see_self_assessments"] is False
    documents = get(w, "ref", f"/api/frontend/matches/{w.match.id}")["documents"]
    assert documents["can_start_assessment"] is False
    assert [(s["id"], s["can_edit"]) for s in documents["assessments"]] == [(draft, False)]

    set_form(w.db, True)
    complete(w, draft)
    submit(w, draft)
    set_form(w.db, False)
    assert session_user(w.c["coach"])["can_see_self_assessments"] is True
    assert [s["id"] for s in get(w, "coach", "/self-assessments")["submitted"]] == [draft]


def test_an_administrator_turns_the_form_off_and_on(w):
    sa_id = new_standalone(w)
    url = f"/workspaces/{A}/self-assessment-form"
    w.db.get(Workspace, A).coordinator_id = w.u["coach"].id
    w.db.commit()
    for who in ("coach", "ref"):
        assert post(w, who, url, expect=(403,), active="0")
    assert w.db.get(Workspace, A).self_assessment_form is True

    def listed():
        return next(i for i in get(w, "admin", "/admin/workspaces")["items"] if i["id"] == A)["self_assessment_form"]

    post(w, "admin", url, active="0")
    w.db.expire_all()
    assert listed() is False and sheet(w, sa_id) is not None
    refused(edit(w, "ref", sa_id, expect=(403,)))
    post(w, "admin", url, active="1")
    assert listed() is True
    edit(w, "ref", sa_id, opinion="Znów można")
    assert sheet(w, sa_id).opinion == "Znów można"
    events = w.db.scalars(select(AuditEvent).where(AuditEvent.action == "workspace.self_assessment_form",
                                                   AuditEvent.status_code == 200)).all()
    assert [e.target for e in events] == [f"workspace {A}"] * 2


def test_the_switch_is_refused_for_an_archived_organization(w):
    w.db.add(Workspace(id=B, name="Inna"))
    w.db.commit()
    assert w.c["admin"].post(f"/workspaces/{B}/archive", headers=JSON).status_code == 200
    r = w.c["admin"].post(f"/workspaces/{B}/self-assessment-form", data={"active": "1"}, headers=JSON)
    assert r.status_code == 403 and "zarchiwizowana" in r.text
    w.db.expire_all()
    assert w.db.get(Workspace, B).self_assessment_form is False
