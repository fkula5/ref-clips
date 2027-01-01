"""A sheet the user may not see is answered with 404, never 403, so its existence is not revealed (a
referee outside the crew knows the match but must not learn that a sheet exists).
"""
from __future__ import annotations

from collections.abc import Callable

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session, object_session

from app import archive, permissions, sheets, workspaces
from app.auth import current_user, require
from app.db import get_db
from app.loaders import get_match, row_workspace, writing_to_match
from app.models import SHEET_DIFFICULTIES, Match, Sheet, User
from app.sheets import SheetError
from app.web import mark_seen

router = APIRouter()

NOT_FOUND = "Nie ma takiego arkusza"


def sheet_for(check: Callable[[User, Sheet], bool], *, gate: Callable[[User, Sheet], bool] = permissions.can_view_sheet):
    """404 when the user fails `gate` or the sheet does not exist in the viewed workspace, so both look the same;
    403 only when `check` fails for someone who passed the gate.
    """
    def dependency(sheet_id: int, db: Session = Depends(get_db), user: User = Depends(current_user),
                   context: int | None = Depends(row_workspace)) -> Sheet:
        sheet = db.get(Sheet, sheet_id)
        if sheet is None or not workspaces.shows(sheet, context) or not gate(user, sheet):
            raise HTTPException(404, NOT_FOUND)
        if not check(user, sheet):
            raise HTTPException(403, "Brak uprawnień do tej operacji")
        return sheet
    return Depends(dependency)


def can_see_or_delete(user: User, sheet: Sheet) -> bool:
    return permissions.can_view_sheet(user, sheet) or permissions.can_delete_sheet(user, sheet)


view_sheet = sheet_for(permissions.can_view_sheet)
edit_sheet = sheet_for(permissions.can_edit_sheet)
delete_sheet_dep = sheet_for(permissions.can_delete_sheet, gate=can_see_or_delete)


async def posted_values(request: Request) -> dict[str, str]:
    return {k: v for k, v in (await request.form()).items() if isinstance(v, str)}


def _data(sheet: Sheet, user: User) -> JSONResponse:
    writable = archive.writable(object_session(sheet), sheet)
    return JSONResponse({
        "id": sheet.id, "match": {"id": sheet.match_id, "title": sheet.match.title},
        "author": sheet.coach.name, "published": sheet.is_published,
        "can_edit": writable and permissions.can_edit_sheet(user, sheet),
        "can_publish": writable and permissions.can_publish_sheet(user, sheet),
        "can_delete": writable and permissions.can_delete_sheet(user, sheet),
        "changes": [] if sheet.is_published else sheets.crew_changes(sheet),
        "values": sheets.form_values(sheet),
        "difficulties": [{"value": key, "label": label} for key, label in SHEET_DIFFICULTIES.items()],
        "columns": [{
            "id": col.id, "label": col.label, "overall": sheets.overall_key(col),
            "recommendation": sheets.recommendation_key(col),
            "fields": [{"key": sheets.cell_key(row, col), "label": row.name} for row in sheet.rows],
        } for col in sheet.columns],
    }, headers={"Cache-Control": "no-store"})


@router.post("/matches/{match_id}/sheets")
def open_sheet(db: Session = Depends(get_db), match: Match = Depends(get_match),
               user: User = require(permissions.can_create_sheet, writing_to_match),
               workspace_id: int = Depends(writing_to_match)):
    try:
        sheet, _ = sheets.create(db, match, user, workspace_id)
    except SheetError as exc:
        raise HTTPException(exc.status_code, str(exc)) from None
    db.commit()
    return JSONResponse({"id": sheet.id, "editing": True})


@router.get("/sheets/{sheet_id}")
def show_sheet(request: Request, db: Session = Depends(get_db), sheet: Sheet = view_sheet,
               user: User = Depends(current_user)):
    mark_seen(request, db, sheet_id=sheet.id)
    return _data(sheet, user)


@router.get("/sheets/{sheet_id}/edit")
def edit_form(request: Request, sheet: Sheet = edit_sheet):
    return _data(sheet, request.state.user)


@router.post("/sheets/{sheet_id}/edit")
def save_sheet(db: Session = Depends(get_db), sheet: Sheet = edit_sheet,
               user: User = Depends(current_user), posted: dict[str, str] = Depends(posted_values)):
    """`action` is save, publish, or refresh (crew of a draft)."""
    action = posted.get("action", "save")
    if action == "refresh" and sheet.is_published:
        action = "save"  # the crew of a published sheet is frozen
    if action == "publish" and not permissions.can_publish_sheet(user, sheet):
        raise HTTPException(403, "Brak uprawnień do tej operacji")
    try:
        sheets.save(db, sheet, posted, publish=action == "publish")
        notes = sheets.refresh_crew(db, sheet) if action == "refresh" else []
    except SheetError as exc:
        db.rollback()
        raise HTTPException(exc.status_code, " ".join(exc.errors)) from exc
    db.commit()
    return JSONResponse({"id": sheet.id, "editing": not sheet.is_published, "notes": notes})


@router.post("/sheets/{sheet_id}/delete")
def delete_sheet(db: Session = Depends(get_db), sheet: Sheet = delete_sheet_dep):
    match_id = sheet.match_id
    db.delete(sheet)
    db.commit()
    return JSONResponse({"match_id": match_id})
