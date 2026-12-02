"""The page for adding a clip without a match. The file goes through the tus upload (`app/routers/uploads.py`)
with the form's values in the upload metadata; this module only shows the form.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from app import config, leagues, permissions, services, standalone, tags
from app.auth import require
from app.db import get_db
from app.models import User
from app.web import render

router = APIRouter()


def default_values(user: User) -> dict:
    return {"league": "", "function": "", "referee_user": str(user.id) if "referee" in user.roles else "",
            "referee_name": "", "category_id": "", "custom_category": "", "description": "", "tag_ids": []}


@router.get("/clips/new")
def new_standalone_clip(request: Request, db: Session = Depends(get_db),
                        user: User = require(permissions.can_add_standalone_clip)):
    if request.headers.get("accept") == "application/json":
        return JSONResponse({
            "values": default_values(user),
            "levels": [{"value": name, "label": name} for name in leagues.active_names(db)],
            "referees": [{"value": str(u.id), "label": u.name} for u in services.referee_candidates(db)],
            "functions": [{"value": key, "label": label} for key, label in standalone.FUNCTIONS.items()],
            "categories": [{"value": str(c.id), "label": c.name, "custom": c.is_custom}
                           for c in services.active_categories(db)],
            "tags": [{"id": t.id, "code": t.code, "name": t.name, "description": t.description}
                     for t in tags.ordered(db)],
            "can_manage_leagues": permissions.can_manage_leagues(user),
            "max_bytes": config.STANDALONE_MAX_BYTES, "max_seconds": config.STANDALONE_MAX_SECONDS,
            "chunk_bytes": config.UPLOAD_CHUNK_BYTES,
        }, headers={"Cache-Control": "no-store"})
    return render(
        request, "standalone_new.html", values=default_values(user), levels=leagues.active_names(db),
        referees=services.referee_candidates(db), categories=services.active_categories(db),
        tag_choices=tags.ordered(db), functions=standalone.FUNCTIONS,
        max_minutes=config.STANDALONE_MAX_SECONDS // 60, max_seconds=config.STANDALONE_MAX_SECONDS,
        max_bytes=config.STANDALONE_MAX_BYTES)
