from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from app import permissions, referee_profile, sharing
from app.auth import require
from app.db import get_db
from app.loaders import current_workspace
from app.models import RATING_VERDICTS, User
from app.pagination import parse_page
from app.textutil import format_clock
from app.timeutil import local

router = APIRouter(prefix="/referees")


def _tally(value: referee_profile.Tally) -> dict:
    return {"clips": value.clips, "rated": value.rated, "unrated": value.unrated, "verdicts": value.verdicts}


@router.get("/{user_id}")
def referee_profile_page(request: Request, user_id: int, db: Session = Depends(get_db),
                         viewer: User = require(permissions.can_view_referee_profile),
                         workspace_id: int | None = Depends(current_workspace)):
    person = referee_profile.referee_or_none(db, viewer, user_id, workspace_id)
    if person is None:
        raise HTTPException(404, "Nie ma takiego sędziego")
    period = referee_profile.parse_period(request.query_params.get("range"))
    profile = referee_profile.build(db, viewer, person, period, parse_page(request.query_params.get("page")),
                                    workspace_id)
    key = referee_profile.person_key(person)
    return JSONResponse({
        "name": person.name, "active": person.is_active, "person": key,
        "period": period, "since": profile.since.isoformat() if profile.since else "",
        "periods": [{"value": value, "label": label} for value, label in referee_profile.PERIODS.items()],
        "verdicts": RATING_VERDICTS, "match_count": profile.match_count,
        "total": _tally(profile.total), "uncategorised": profile.uncategorised,
        "page": profile.pager.page, "pages": profile.pager.pages,
        "groups": [{"id": group.id, "name": group.name} for group in profile.groups],
        "matches": [{"id": row.match.id, "name": row.match.title,
                     "level": row.match.level, "function": row.function, "tally": _tally(row.tally),
                     "shared": sharing.is_shared(row.match, workspace_id)}
                    for row in profile.matches],
        "categories": [{"id": row.category.id, "name": row.category.name, "tally": _tally(row.tally)}
                       for row in profile.categories],
        "clips": [{"id": clip.id, "match": clip.match.title, "category": clip.category_label,
                   "time": format_clock(clip.time_sec), "description": clip.description} for clip in profile.clips],
        "ratings": [{"id": rating.id, "clip_id": rating.clip_id, "author": rating.coach.name,
                     "date": local(rating.created_at), "text": rating.comment, "verdict": RATING_VERDICTS[rating.verdict]}
                    for rating in profile.ratings],
        "comments": [{"id": cm.id, "clip_id": cm.clip_id, "author": cm.author.name,
                      "date": local(cm.created_at), "text": cm.body} for cm in profile.comments],
    }, headers={"Cache-Control": "no-store"})
