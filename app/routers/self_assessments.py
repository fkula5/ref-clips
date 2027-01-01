"""A self-assessment the user may not see is answered with 404, never 403, so nobody learns that a colleague
started one (a crew member knows the match but must not learn that a draft exists). 403 only when the user may
see the sheet but not do what they asked (a coach editing a submitted sheet).
"""
from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import asdict

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from sqlalchemy.orm import Session
from starlette.background import BackgroundTask

from app import archive, leagues, permissions, self_assessment_pdf, self_assessments, share, workspaces
from app.auth import current_user, require
from app.db import get_db
from app.loaders import creation_workspace, current_workspace, get_match, row_workspace, writing_to_match
from app.models import Match, SelfAssessment, User
from app.pagination import parse_page
from app.timeutil import local
from app.self_assessments import SelfAssessmentError
from app.web import mark_seen

router = APIRouter()
log = logging.getLogger("self_assessments")

NOT_FOUND = "Nie ma takiej samooceny"


def require_form(db: Session, workspace_id: int) -> None:
    if not self_assessments.has_form(db, workspace_id):
        raise HTTPException(403, self_assessments.NO_FORM_MESSAGE)


def sa_for(check: Callable[[User, SelfAssessment], bool], *, changes: bool = False):
    def dependency(self_assessment_id: int, db: Session = Depends(get_db), user: User = Depends(current_user),
                   context: int | None = Depends(row_workspace)) -> SelfAssessment:
        sa = db.get(SelfAssessment, self_assessment_id)
        if sa is None or not workspaces.shows(sa, context) or not permissions.can_view_self_assessment(user, sa):
            raise HTTPException(404, NOT_FOUND)
        if not check(user, sa):
            raise HTTPException(403, "Brak uprawnień do tej operacji")
        if changes:
            require_form(db, sa.workspace_id)
        return sa
    return Depends(dependency)


view_sa = sa_for(permissions.can_view_self_assessment)
edit_form_sa = sa_for(permissions.can_edit_self_assessment)  # the editor's data: a read
edit_sa = sa_for(permissions.can_edit_self_assessment, changes=True)
delete_sa = sa_for(permissions.can_delete_self_assessment, changes=True)
reopen_sa = sa_for(permissions.can_reopen_self_assessment, changes=True)


async def posted(request: Request) -> tuple[dict[str, str], list[int]]:
    """The text fields and the ids of the clip rows in the order the form showed them."""
    form = await request.form()
    fields = {k: v for k, v in form.items() if isinstance(v, str)}
    order = [int(v) for v in form.getlist("row") if isinstance(v, str) and v.isdigit()]
    return fields, order


def summary(sa: SelfAssessment) -> dict:
    return {"id": sa.id, "title": sa.title, "author": sa.author.name, "published": sa.is_submitted,
            "match_id": sa.match_id, "standalone": sa.is_standalone,
            "level": sa.league if sa.is_standalone else sa.match.level,
            "date": local(sa.submitted_at if sa.is_submitted else sa.updated_at, "%d.%m.%Y %H:%M")}


def _data(db: Session, sa: SelfAssessment, user: User) -> JSONResponse:
    writable = self_assessments.writable(db, sa)
    editing = writable and permissions.can_edit_self_assessment(user, sa)
    hints = self_assessments.clip_hint(sa) if editing else {}
    return JSONResponse({
        **summary(sa), "header": asdict(self_assessments.header(sa)),
        "form": self_assessments.has_form(db, sa.workspace_id),
        "mine": sa.user_id == user.id, "submitted_at": local(sa.submitted_at, "%d.%m.%Y %H:%M"),
        "can_edit": editing, "can_delete": writable and permissions.can_delete_self_assessment(user, sa),
        "can_reopen": writable and permissions.can_reopen_self_assessment(user, sa),
        "league_names": leagues.active_names(db) if editing and not sa.match_id else [],
        "questions": [{"key": key, "label": label} for key, label in self_assessments.QUESTIONS],
        "header_fields": [{"key": key, "label": label} for key, label, _ in self_assessments.HEADER_FIELDS],
        "min_clips": self_assessments.MIN_CLIPS,
        "values": self_assessments.form_values(sa),
        "rows": [{
            "id": row.id, "clip_id": row.clip_id, "manual": row.is_manual, "name": row.name_label,
            "deleted": not row.is_manual and row.clip_id is None,
            "time": row.time_label, "hint": hints.get(row.id), "name_key": self_assessments.name_key(row),
            "desc_key": self_assessments.desc_key(row),
        } for row in self_assessments.ordered(sa, None)],
        "available": [{"id": clip.id, "label": f"{name} · {time}"}
                      for clip, time, name in self_assessments.available_clips(db, sa)] if editing else [],
    }, headers={"Cache-Control": "no-store"})


@router.get("/self-assessments")
def list_page(request: Request, db: Session = Depends(get_db),
              user: User = require(permissions.can_view),
              workspace_id: int | None = Depends(current_workspace)):
    # Without a workspace there is no role to ask about, and the lists below are empty anyway.
    if workspace_id is not None and not permissions.can_see_self_assessments(user, workspace_id):
        raise HTTPException(403, "Brak uprawnień do tej operacji")
    submitted, pager, mine = self_assessments.listing(db, user, parse_page(request.query_params.get("page")),
                                                      workspace_id)
    form = self_assessments.has_form(db, workspace_id)
    return JSONResponse({
        "mine": [summary(sa) for sa in mine], "submitted": [summary(sa) for sa in submitted],
        "page": pager.page, "pages": pager.pages, "form": form,
        "can_create": (form and not archive.is_archived(db, workspace_id)
                       and permissions.can_create_standalone_self_assessment(user, workspace_id)),
        "staff": permissions.can_view_submitted_self_assessments(user, workspace_id),
    }, headers={"Cache-Control": "no-store"})


@router.get("/self-assessments/new")
def new_standalone(db: Session = Depends(get_db),
                   user: User = require(permissions.can_create_standalone_self_assessment, creation_workspace),
                   workspace_id: int = Depends(creation_workspace)):
    """Nothing is created here (a reload must not start another draft): the Vue screen asks first."""
    require_form(db, workspace_id)
    return JSONResponse({"can_create": True}, headers={"Cache-Control": "no-store"})


@router.post("/self-assessments/new")
def open_standalone(db: Session = Depends(get_db), _tab: int | None = Depends(row_workspace),
                    user: User = require(permissions.can_create_standalone_self_assessment, creation_workspace),
                    workspace_id: int = Depends(creation_workspace)):
    require_form(db, workspace_id)
    sa = self_assessments.create_standalone(db, user, workspace_id)
    db.commit()
    return JSONResponse({"id": sa.id, "editing": True}, headers={"Location": f"/self-assessments/{sa.id}/edit"})


@router.post("/matches/{match_id}/self-assessments")
def open_sa(db: Session = Depends(get_db), match: Match = Depends(get_match),
            workspace_id: int = Depends(writing_to_match), user: User = Depends(current_user)):
    if not permissions.can_fill_self_assessment(user, match, workspace_id):
        raise HTTPException(403, "Brak uprawnień do tej operacji")
    require_form(db, workspace_id)
    sa, _ = self_assessments.get_or_create(db, match, user, workspace_id)
    db.commit()
    return JSONResponse({"id": sa.id, "editing": not sa.is_submitted})


@router.get("/self-assessments/{self_assessment_id}")
def show(request: Request, db: Session = Depends(get_db), sa: SelfAssessment = view_sa):
    mark_seen(request, db, self_assessment_id=sa.id)
    return _data(db, sa, request.state.user)


def render_pdf_or_503(sa: SelfAssessment) -> bytes:
    try:
        return self_assessment_pdf.render_pdf(sa)
    except OSError:  # WeasyPrint's system libraries (pango) are missing
        log.error("PDF rendering failed", exc_info=True)
        raise HTTPException(503, "Eksport do PDF jest niedostępny na tym serwerze. Użyj „Drukuj”.") from None


@router.get("/self-assessments/{self_assessment_id}/pdf")
def pdf(sa: SelfAssessment = view_sa):
    content = render_pdf_or_503(sa)
    name = self_assessments.pdf_filename(sa)
    return Response(content, media_type="application/pdf", headers={
        "Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "private, no-store"})


@router.get("/self-assessments/{self_assessment_id}/zip")
def zip_archive(sa: SelfAssessment = view_sa):
    if not sa.is_submitted:
        raise HTTPException(409, "ZIP z klipami jest dostępny dopiero po wysłaniu samooceny.")
    content = render_pdf_or_503(sa)
    try:
        path = self_assessments.build_zip(sa, content)
    except share.ZipBusy:
        raise HTTPException(503, "Serwer przygotowuje teraz inne paczki. Spróbuj ponownie za chwilę.",
                            headers={"Retry-After": "10"}) from None
    except share.ZipNoSpace:
        raise HTTPException(503, "Serwer nie ma teraz miejsca na przygotowanie paczki. Spróbuj później.",
                            headers={"Retry-After": "600"}) from None
    return FileResponse(path, media_type="application/zip", filename=self_assessments.zip_filename(sa),
                        headers={"Cache-Control": "private, no-store"},
                        background=BackgroundTask(path.unlink, missing_ok=True))


@router.get("/self-assessments/{self_assessment_id}/edit")
def edit_form(request: Request, db: Session = Depends(get_db), sa: SelfAssessment = edit_form_sa):
    return _data(db, sa, request.state.user)


@router.post("/self-assessments/{self_assessment_id}/edit")
def save(db: Session = Depends(get_db), sa: SelfAssessment = edit_sa,
         body: tuple[dict[str, str], list[int]] = Depends(posted)):
    """`action` is save, submit, or a row action: add:<clip id>, manual, remove:<row id>, up:<row id>, down:<row id>."""
    fields, order = body
    action = fields.get("action", "save")
    try:
        self_assessments.save(db, sa, fields, order, action)
    except SelfAssessmentError as exc:
        if exc.saved:
            db.commit()
        else:
            db.rollback()
        note = "Nie wysłano samooceny. Szkic został zapisany." if exc.saved else None
        raise HTTPException(exc.status_code, " ".join([*([note] if note else []), *exc.errors])) from exc
    db.commit()
    return JSONResponse({"id": sa.id, "editing": not sa.is_submitted})


@router.post("/self-assessments/{self_assessment_id}/delete")
def delete(db: Session = Depends(get_db), sa: SelfAssessment = delete_sa):
    db.delete(sa)
    db.commit()
    return JSONResponse({"deleted": True})


@router.post("/self-assessments/{self_assessment_id}/reopen")
def reopen(db: Session = Depends(get_db), sa: SelfAssessment = reopen_sa):
    self_assessments.reopen(sa)
    db.commit()
    return JSONResponse({"id": sa.id, "editing": False})
