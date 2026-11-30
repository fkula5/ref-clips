"""The page for adding a clip without a match. The file goes through the tus upload (`app/routers/uploads.py`)
with the form's values in the upload metadata; this module only shows the form.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Request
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
    return render(
        request, "standalone_new.html", values=default_values(user), levels=leagues.active_names(db),
        referees=services.referee_candidates(db), categories=services.active_categories(db),
        tag_choices=tags.ordered(db), functions=standalone.FUNCTIONS,
        max_minutes=config.STANDALONE_MAX_SECONDS // 60, max_seconds=config.STANDALONE_MAX_SECONDS,
        max_bytes=config.STANDALONE_MAX_BYTES)
