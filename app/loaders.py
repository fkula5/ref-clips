from fastapi import Depends, HTTPException, Request
from sqlalchemy.orm import Session

from app import archive, workspaces
from app.auth import current_user
from app.db import get_db
from app.models import Clip, Comment, Match, MatchScoresheet, PeriodMark, ShareLink, TrainingSet, User, Video


def current_workspace(request: Request, db: Session = Depends(get_db),
                      user: User = Depends(current_user)) -> int | None:
    return workspaces.current(db, user, request.state.session)


def creation_workspace(workspace_id: int | None = Depends(current_workspace), db: Session = Depends(get_db)) -> int:
    """Where content without a parent is created; content made from a parent takes the parent's workspace."""
    if workspace_id is None:
        raise HTTPException(403, workspaces.NO_WORKSPACE_MESSAGE)
    archive.require_live(db, workspace_id)
    return workspace_id


def get_match(match_id: int, db: Session = Depends(get_db), user: User = Depends(current_user)) -> Match:
    match = workspaces.get(db, user, Match, match_id)
    if match is None or match.standalone:  # the carrier of a clip without a match is not a match page
        raise HTTPException(404, "Nie ma takiego meczu")
    return match


def get_video(video_id: int, db: Session = Depends(get_db), user: User = Depends(current_user)) -> Video:
    video = workspaces.get(db, user, Video, video_id)
    if video is None or video.match.standalone:  # the file of a clip without a match is not a recording
        raise HTTPException(404, "Nie ma takiego nagrania")
    return video


def get_clip(clip_id: int, db: Session = Depends(get_db), user: User = Depends(current_user)) -> Clip:
    clip = workspaces.get(db, user, Clip, clip_id)
    if clip is None:
        raise HTTPException(404, "Nie ma takiego klipu")
    return clip


def get_mark(mark_id: int, db: Session = Depends(get_db), user: User = Depends(current_user)) -> PeriodMark:
    mark = workspaces.get(db, user, PeriodMark, mark_id)
    if mark is None:
        raise HTTPException(404, "Nie ma takiego znacznika")
    return mark


def get_comment(comment_id: int, db: Session = Depends(get_db), user: User = Depends(current_user)) -> Comment:
    comment = workspaces.get(db, user, Comment, comment_id)
    if comment is None:
        raise HTTPException(404, "Nie ma takiego komentarza")
    return comment


def get_share_link(link_id: int, db: Session = Depends(get_db), user: User = Depends(current_user)) -> ShareLink:
    link = workspaces.get(db, user, ShareLink, link_id)
    if link is None:
        raise HTTPException(404, "Nie ma takiego linku")
    return link


def get_training_set(set_id: int, db: Session = Depends(get_db),
                     user: User = Depends(current_user)) -> TrainingSet:
    training_set = workspaces.get(db, user, TrainingSet, set_id)
    if training_set is None:
        raise HTTPException(404, "Nie ma takiego zestawu")
    return training_set


def get_scoresheet(match_id: int, scoresheet_id: int, db: Session = Depends(get_db),
                   user: User = Depends(current_user)) -> MatchScoresheet:
    """A file addressed under another match's URL does not exist."""
    scoresheet = workspaces.get(db, user, MatchScoresheet, scoresheet_id)
    if scoresheet is None or scoresheet.match_id != match_id:
        raise HTTPException(404, "Nie ma takiego pliku protokołu")
    return scoresheet
