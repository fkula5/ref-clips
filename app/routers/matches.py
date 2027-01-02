from __future__ import annotations

from datetime import date as date_type
from datetime import datetime

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import archive, leagues, permissions, services, uploads
from app.auth import require
from app.db import get_db
from app.loaders import creation_workspace, get_match
from app.models import OFFICIAL_FUNCTIONS, Match, UploadSession, User
from app.storage import storage
from app.timeutil import local_tz

router = APIRouter()

TEAM_FIELDS = ("team_a_name", "team_a_color", "team_b_name", "team_b_color")


def match_form(
    date: str = Form(""), level: str = Form(""),
    team_a_name: str = Form(""), team_a_color: str = Form("białe"),
    team_b_name: str = Form(""), team_b_color: str = Form("ciemne"),
    cc_user: str = Form(""), cc_name: str = Form(""), u1_user: str = Form(""),
    u1_name: str = Form(""), u2_user: str = Form(""), u2_name: str = Form(""),
) -> dict[str, str]:
    return dict(locals())


def _form_values(match: Match | None, user: User | None = None) -> dict:
    values: dict = {"date": "", "level": "", "team_a_name": "", "team_a_color": "białe",
                    "team_b_name": "", "team_b_color": "ciemne"}
    for function in OFFICIAL_FUNCTIONS:
        values[f"{function.lower()}_user"] = ""
        values[f"{function.lower()}_name"] = ""
    if match is not None:
        values.update(date=match.date.isoformat(), level=match.level,
                      **{f: getattr(match, f) for f in TEAM_FIELDS})
        for official in match.officials:
            key = official.function.lower()
            values[f"{key}_user"] = str(official.user_id) if official.user_id else ""
            values[f"{key}_name"] = official.name or ""
    else:
        values["date"] = datetime.now(local_tz()).date().isoformat()  # "today" in the local timezone, not UTC
        if user is not None:
            values["cc_user"] = str(user.id)
    return values


def _assigned(match: Match) -> list[int]:
    return [o.user_id for o in match.officials if o.user_id is not None]


def _form_response(db: Session, user: User, match: Match | None, values: dict, workspace_id: int,
                   error: str | None = None, status_code: int = 200):
    levels, extra_level = leagues.match_form_choices(db, match.level if match else "")
    referees = services.referee_candidates(db, workspace_id, _assigned(match) if match else ())
    if error is not None:
        raise HTTPException(status_code, error)
    return JSONResponse({
        "values": values, "levels": levels, "extra_level": extra_level,
        "can_manage_leagues": permissions.can_manage_leagues(user),
        "referees": [{"value": str(referee.id), "label": referee.name} for referee in referees],
    }, headers={"Cache-Control": "no-store"})


FIELD_LIMITS = {"level": ("Liga", 100), "team_a_name": ("Nazwa drużyny A", 100),
                "team_a_color": ("Kolor strojów drużyny A", 50), "team_b_name": ("Nazwa drużyny B", 100),
                "team_b_color": ("Kolor strojów drużyny B", 50)}


def _save(db: Session, user: User, match: Match, form: dict[str, str]) -> None:
    try:
        match.date = date_type.fromisoformat(form["date"])
    except ValueError:
        raise services.MatchFormError("Podaj poprawną datę meczu.") from None
    for field, (label, limit) in FIELD_LIMITS.items():
        if len(form[field].strip()) > limit:
            raise services.MatchFormError(f"{label}: najwyżej {limit} znaków.")
    if not leagues.allowed_for_match(db, form["level"], match.level):
        raise services.MatchFormError("Wybierz ligę z listy.")
    officials = services.officials_from_form(db, form, match.workspace_id, _assigned(match))
    if not permissions.can_save_match(user, match.workspace_id, [user_id for _, user_id, _ in officials]):
        raise services.MatchForbiddenError(
            "Jako sędzia możesz zapisać tylko mecz, w którego obsadzie jesteś — wybierz swoje konto "
            "na jednej z pozycji.")
    match.level = form["level"].strip()
    for field in TEAM_FIELDS:
        setattr(match, field, form[field].strip())
    services.set_officials(db, match, officials)


@router.get("/matches/new")
def new_match(db: Session = Depends(get_db), user: User = require(permissions.can_create_match, creation_workspace),
              workspace_id: int = Depends(creation_workspace)):
    referee = user.id in {u.id for u in services.referee_candidates(db, workspace_id)}
    return _form_response(db, user, None, _form_values(None, user if referee else None), workspace_id)


@router.post("/matches")
def create_match(db: Session = Depends(get_db),
                 user: User = require(permissions.can_create_match, creation_workspace),
                 workspace_id: int = Depends(creation_workspace), form: dict[str, str] = Depends(match_form)):
    match = Match(created_by=user.id, workspace_id=workspace_id)
    try:
        _save(db, user, match, form)
    except services.MatchFormError as exc:
        db.rollback()
        return _form_response(db, user, None, form, workspace_id, str(exc), exc.status_code)
    db.add(match)
    db.commit()
    return JSONResponse({"id": match.id}, status_code=201, headers={"Location": f"/matches/{match.id}"})


@router.get("/matches/{match_id}/edit")
def edit_match(db: Session = Depends(get_db), match: Match = Depends(get_match),
               user: User = require(permissions.can_edit_match, get_match)):
    return _form_response(db, user, match, _form_values(match), match.workspace_id)


@router.post("/matches/{match_id}")
def update_match(request: Request, db: Session = Depends(get_db), match: Match = Depends(get_match),
                 user: User = require(permissions.can_edit_match, get_match),
                 form: dict[str, str] = Depends(match_form)):
    try:
        _save(db, user, match, form)
    except services.MatchFormError as exc:
        db.rollback()
        return _form_response(db, user, match, form, match.workspace_id, str(exc), exc.status_code)
    db.commit()
    return JSONResponse({"id": match.id})


@router.post("/matches/{match_id}/delete")
def delete_match(request: Request, db: Session = Depends(get_db), match: Match = Depends(get_match),
                 user: User = require(permissions.can_delete_match, get_match)):
    videos = list(match.videos)
    files = [s.path for s in match.scoresheets]
    files += [uploads.part_key(up.id)
              for up in db.scalars(select(UploadSession).where(UploadSession.match_id == match.id))]
    archive.refuse_frozen(db, match)
    db.delete(match)
    db.commit()
    for video in videos:
        services.remove_video_files(video)
    for key in files:
        storage.delete(key)
    return Response(status_code=204)
