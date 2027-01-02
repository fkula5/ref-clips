"""With shared matches on, only a match's home workspace changes the match and what belongs to it. A request that
names a match, recording, clip, marker, scoresheet file or public link in its path is refused while another
workspace is viewed, administrators included. A new route is therefore home only until it is listed here or in
`sharing.OWN_ROW_WRITES`. Routes without such an id check for themselves (uploads, public links of clips).
"""
from __future__ import annotations

from fastapi import Depends, HTTPException, Request
from sqlalchemy.orm import Session

from app import sharing, workspaces
from app.db import get_db
from app.models import Clip, Match, MatchScoresheet, PeriodMark, ShareLink, Video

HOME_ONLY_READS = frozenset({
    ("GET", "/matches/{match_id}/edit"),
    ("GET", "/matches/{match_id}/describe"),
    ("GET", "/videos/{video_id}/edit"),
    ("GET", "/videos/{video_id}/download"),
})

ELSEWHERE: dict[tuple[str, str], str] = {
    **dict.fromkeys(sharing.OWN_ROW_WRITES, "writes the viewed workspace's own rows"),
    ("POST", "/api/videos/{video_id}/watch"): "watching together is playing",
    ("POST", "/admin/videos/{video_id}/purge"): "the disk page is global; retention follows the home workspace",
}

PATH_OBJECTS = {"match_id": Match, "video_id": Video, "mark_id": PeriodMark, "clip_id": Clip,
                "scoresheet_id": MatchScoresheet, "link_id": ShareLink}


def _matches(obj) -> list[Match]:
    match obj:
        case Match():
            return [obj]
        case PeriodMark():
            return [obj.video.match]
        case ShareLink():
            return [obj.video.match] if obj.video is not None else [item.clip.match for item in obj.items]
        case _:
            return [obj.match]


def guard_request(request: Request, db: Session = Depends(get_db)) -> None:
    """Part of `auth.PROTECTED`, after the user is known."""
    if not sharing.enabled():
        return
    key = (request.method, getattr(request.scope.get("route"), "path", None))
    if request.method in ("GET", "HEAD", "OPTIONS") and key not in HOME_ONLY_READS:
        return
    # A training set's routes name a clip of the set, and follow the set's workspace.
    if key in ELSEWHERE or "set_id" in request.path_params:
        return
    user = request.state.user
    context = workspaces.current(db, user, request.state.session)
    for name, value in request.path_params.items():
        model = PATH_OBJECTS.get(name)
        number = sharing.path_id(value)
        if model is None or number is None:
            continue
        obj = db.get(model, number)
        if obj is None or not workspaces.can_access(db, user, obj):
            continue  # the route answers that there is no such object
        if not all(sharing.at_home(match, context) for match in _matches(obj)):
            raise HTTPException(403, sharing.HOME_ONLY_MESSAGE)
