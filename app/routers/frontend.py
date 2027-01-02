"""JSON endpoints for the Vue frontend; reuse existing sessions and match services."""
from fastapi import APIRouter, Depends, Form, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from app import (accounts, archive, audit, auth, clip_list, config, feedback, groups, leagues, match_list,
                 permissions, referee_profile, retention, scoresheets, security, self_assessments, services, share,
                 sharing, sheets, standalone, tags, training_sets, workspaces)
from app.db import get_db
from app.loaders import current_workspace, get_clip, get_match, get_training_set, get_video
from app.models import (CLIP_STATUSES, PERIODS, RATING_VERDICTS, VIDEO_STATUSES, AuthSession, Clip, Match,
                        SelfAssessment, Sheet, TrainingGroup, TrainingSet, User, Video, Workspace)
from app.routers.auth import THROTTLE_MESSAGE
from app.routers.clips import convert_percent
from app.routers.describe import cut_problem, editor_data, tag_data
from app import video as vid
from app.storage import storage
from app.textutil import format_clock
from app.timeutil import local
from app.web import color_hex, mark_seen

public_router = APIRouter(prefix="/api/frontend", dependencies=auth.PUBLIC)
router = APIRouter(prefix="/api/frontend", dependencies=auth.PROTECTED)


def user_data(db: Session, user: User, session: AuthSession) -> dict:
    """Roles and the menu flags are those of the session's current workspace."""
    workspace_id = workspaces.current(db, user, session)
    available = [{"id": w.id, "name": w.name, "archived": w.archived_at is not None}
                 for w in workspaces.available(db, user)]
    current = db.get(Workspace, workspace_id) if workspace_id is not None else None
    live = current is None or current.archived_at is None
    return {"id": user.id, "name": user.name, "email": user.email,
            "roles": sorted(user.roles_in(workspace_id)),
            "workspaces": available,
            "pending_workspaces": workspaces.pending_names(db, user.id),
            "workspace": next((w for w in available if w["id"] == workspace_id), None),
            "can_see_members": current is not None and permissions.can_view_members(user, current),
            "can_create_match": live and permissions.can_create_match(user, workspace_id),
            "can_access_admin": permissions.can_access_admin(user),
            "can_see_self_assessments": self_assessments.offered(db, user, workspace_id),
            "can_add_standalone_clip": live and permissions.can_add_standalone_clip(user, workspace_id)}


def match_data(match: Match, state: services.MatchState, context: int | None) -> dict:
    return {
        "shared": sharing.is_shared(match, context),
        "id": match.id, "date": match.date.isoformat(), "teams": match.teams, "level": match.level,
        "officials": [{"function": o.function, "name": o.display_name, "user_id": o.user_id}
                      for o in match.officials],
        "state": {"code": state.code, "label": state.label, "detail": state.detail},
    }


def clip_summary(clip: Clip) -> dict:
    return {
        "id": clip.id, "time": format_clock(clip.time_sec),
        "category": clip.category_label, "description": clip.description,
        "described": clip.is_described, "status": CLIP_STATUSES.get(clip.status, clip.status),
        "status_key": clip.status, "tags": [tag_data(tag) for tag in clip.tags],
    }


def options(choices) -> list[dict[str, str]]:
    return [{"value": str(value), "label": label} for value, label in choices]


@router.get("/clips")
def clips_index(request: Request, response: Response, db: Session = Depends(get_db),
                user: User = auth.require(permissions.can_view),
                workspace_id: int | None = Depends(current_workspace)):
    response.headers["Cache-Control"] = "no-store"
    filters = clip_list.parse_filters(request.query_params)
    clips, pager = clip_list.select_clip_page(db, filters, workspace_id=workspace_id, rows_of=workspace_id)
    stats = clip_list.clip_stats(db, clips, workspace_id)
    live = not archive.is_archived(db, workspace_id)
    member = workspace_id is not None  # without a membership not even the shared dictionaries are shown
    return {
        "items": [{
            **clip_summary(clip), "match": {"id": clip.match_id, "title": clip.match.title},
            "standalone": clip.match.standalone, "league": clip.match.level if clip.match.standalone else None,
            "official": clip.official_label,
            "period": services.period_label(clip.video.marks, clip.time_sec),
            "comments": stats[clip.id].comments,
            "ratings": sum(count for _, count in stats[clip.id].ratings),
            "shareable": live and sharing.at_home(clip.match, workspace_id) and share.offerable(user, clip),
            "exportable": share.has_file(clip), "shared": sharing.is_shared(clip.match, workspace_id),
        } for clip in clips],
        "page": pager.page, "pages": pager.pages, "total": pager.total,
        "share_days": config.SHARE_DAYS, "share_limit": config.SHARE_MAX_CLIPS,
        "can_export": config.ENABLE_V2_FEATURES,
        "tags": [{**tag_data(tag), "description": tag.description} for tag in tags.ordered(db)] if member else [],
        "options": {
            "match_id": options((match.id, match.title) for match in
                                db.scalars(select(Match).where(standalone.real_matches(),
                                                               sharing.shown_in(workspace_id))
                                           .order_by(Match.date.desc(), Match.id.desc()))),
            "person": options([*services.people(db, workspace_id), (clip_list.TEAM, "Cały zespół")]),
            "category_id": options((c.id, c.name) for c in services.all_categories(db)) if member else [],
            "period": options([*((period, period) for period in PERIODS), (clip_list.NO_PERIOD, "Nieustalona")]),
            "described": options([(clip_list.DESCRIBED_YES, "Opisane"), (clip_list.DESCRIBED_NO, "Nieopisane")]),
            "source": options(clip_list.SOURCE_CHOICES[1:]),
            "rating": options(clip_list.RATING_CHOICES),
            "group": options((group.id, group.name) for group in groups.all_groups(db, workspace_id)),
        },
    }


@router.get("/clips/{clip_id}")
def clip_detail(request: Request, response: Response, db: Session = Depends(get_db),
                clip: Clip = Depends(get_clip), user: User = auth.require(permissions.can_view),
                context: int | None = Depends(current_workspace)):
    response.headers["Cache-Control"] = "no-store"
    mark_seen(request, db, clip_id=clip.id)
    viewing = workspaces.viewing(clip.match, context)
    comments, older = feedback.comments_of(db, workspace_id=viewing, clip_id=clip.id)
    navigation = clip_list.parse_filters(request.query_params)
    siblings = clip_list.select_clips(db, navigation, workspace_id=viewing or clip.match.workspace_id, rows_of=viewing,
                                      match_id=clip.match_id)
    previous, following = services.neighbours(siblings, clip)
    video = clip.video
    playable = clip.status == "cut" and clip.clip_path and storage.exists(clip.clip_path)
    full_recording = (not clip.match.standalone and not video.purged_at and video.status == "ready" and video.proxy_path
                      and storage.exists(video.proxy_path))
    problem = cut_problem(clip)
    live = archive.writable(db, clip)  # of the clip's own content; the viewed workspace's rows freeze with it alone
    editing = live and sharing.at_home(clip.match, context)
    rows_live = viewing is not None and not archive.is_archived(db, viewing)
    set_workspace = viewing if sharing.enabled() and not clip.match.standalone else clip.match.workspace_id
    public = None
    if sharing.at_home(clip.match, context) and permissions.can_share_clip(user, clip):
        public = {
            "can_create": live and bool(playable),
            "archived": not live,
            "days": config.SHARE_DAYS,
            "links": [{
                "id": link.id, "expiry": local(link.expires_at), "views": link.view_count,
                "can_revoke": permissions.can_revoke_share(user, link),
            } for link in share.active_links(db, clip.id)],
        }
    own = clip.match.standalone
    editor = editor_data(db, clip, user) if editing and permissions.can_describe_clip(user, clip) else None
    start, end = services.clip_range(clip)
    return {
        **clip_summary(clip),
        "match": {"id": clip.match_id, "title": clip.match.title},
        "standalone": own, "league": clip.match.level if own else None,
        "convert_percent": convert_percent(clip) if own else None,
        "previous": {"id": previous.id, "time": format_clock(previous.time_sec)} if previous and not own else None,
        "next": {"id": following.id, "time": format_clock(following.time_sec)} if following and not own else None,
        "period": services.period_label(video.marks, clip.time_sec),
        "official": clip.official_label,
        "editor": editor,
        "sharing": public,
        "shared": sharing.is_shared(clip.match, context),
        "set_choices": [{
            "id": choice.id, "name": choice.name, "has_clip": choice.has_clip,
        } for choice in training_sets.choices_for(db, clip, set_workspace)]
        if set_workspace is not None and not archive.is_archived(db, set_workspace) and playable
        and permissions.can_add_clip_to_set(user, clip, set_workspace) else None,
        "cut_error": problem["message"] if problem else None,
        "can_recut": editing and bool(problem and problem["can_recut"]
                                      and permissions.can_manage_clips(user, clip.match)),
        "can_delete": editing and permissions.can_delete_clip(user, clip) and not archive.frozen_rows(db, clip),
        "pending": live and clip.status in ("new", "queued"),
        "adjust": {"start": start, "end": end, "time": clip.time_sec, "video_id": video.id, "fps": video.fps or 25}
        if editing and config.ENABLE_V2_FEATURES and full_recording and permissions.can_manage_clips(user, clip.match)
        else None,
        "can_rate": rows_live and permissions.can_rate(user, viewing),
        "can_comment": rows_live,
        "verdicts": [{"value": key, "label": label} for key, label in RATING_VERDICTS.items()],
        "unavailable": clip.status == "cut" and not playable,
        "stream_url": f"/clips/{clip.id}/file?v={clip.clip_version}" if playable else None,
        "recording": {"video_id": video.id, "t": clip.time_sec} if full_recording else None,
        "ratings": [{
            "id": rating.id, "author": rating.coach.name, "date": local(rating.created_at),
            "verdict": RATING_VERDICTS[rating.verdict], "verdict_key": rating.verdict, "text": rating.comment,
            "mine": rating.coach_id == user.id,
            "can_edit": rows_live and permissions.can_edit_rating(user, rating),
            "can_delete": rows_live and permissions.can_delete_rating(user, rating),
        } for rating in feedback.ratings_of(db, clip, viewing)],
        "comments": [{
            "id": comment.id, "author": comment.author.name, "date": local(comment.created_at),
            "text": comment.body,
            "can_edit": rows_live and permissions.can_edit_comment(user, comment),
            "can_delete": rows_live and permissions.can_delete_comment(user, comment),
        } for comment in comments],
        "older_before": older,
    }

@public_router.get("/csrf")
def csrf(request: Request):
    """Reuses the cookie, so a classic login form open in another tab keeps working."""
    token = request.cookies.get(config.CSRF_COOKIE) or security.new_token()
    response = JSONResponse({"csrf_token": token}, headers={"Cache-Control": "no-store"})
    if token != request.cookies.get(config.CSRF_COOKIE):
        auth.set_anon_csrf_cookie(response, token)
    return response


@public_router.post("/login")
def login(request: Request, db: Session = Depends(get_db),
          email: str = Form(""), password: str = Form("")):
    typed = accounts.normalize_email(email)
    audit.annotate(request, action="auth.login_failed", label="Nieudane logowanie",
                   target=f"email {typed}" if accounts.valid_email(typed) else "email (niepoprawny)")
    try:
        user = accounts.authenticate(db, email, password, auth.client_ip(request))
    except accounts.LoginThrottled:
        raise HTTPException(429, THROTTLE_MESSAGE)
    except accounts.InvalidCredentials:
        raise HTTPException(401, "Nieprawidłowy e-mail lub hasło.")
    audit.annotate(request, user_id=user.id, action="auth.login", label="Logowanie", target="")
    accounts.end_session(db, request.cookies.get(config.SESSION_COOKIE))
    token = accounts.create_session(db, user)
    session = accounts.get_session(db, token)
    response = JSONResponse({"user": user_data(db, user, session), "csrf_token": session.csrf_token},
                            headers={"Cache-Control": "no-store"})
    auth.set_session_cookie(response, token)
    return response


@router.get("/session")
def session(request: Request, response: Response, db: Session = Depends(get_db),
            user: User = Depends(auth.current_user)):
    response.headers["Cache-Control"] = "no-store"
    return {"user": user_data(db, user, request.state.session), "csrf_token": request.state.session.csrf_token}


@router.post("/logout")
def logout(request: Request, db: Session = Depends(get_db)):
    accounts.end_session(db, request.cookies.get(config.SESSION_COOKIE))
    response = Response(status_code=204, headers={"Cache-Control": "no-store"})
    auth.clear_session_cookie(response)
    return response


@router.post("/session/workspace")
def switch_workspace(request: Request, db: Session = Depends(get_db), user: User = Depends(auth.current_user),
                     workspace_id: str = Form("")):
    chosen = db.get(Workspace, int(workspace_id)) if workspace_id.isdigit() else None
    if chosen is None or not workspaces.is_member(db, user, chosen.id):
        raise HTTPException(404, "Nie ma takiej organizacji")
    session = request.state.session
    session.workspace_id = chosen.id
    db.commit()
    audit.annotate(request, target=f"workspace {chosen.id}")
    return JSONResponse({"user": user_data(db, user, session)}, headers={"Cache-Control": "no-store"})


# Where an object lives, so that following a link to it can select that workspace. Each one answers 404 exactly
# when the object's own page does.

def _workspace_of(db: Session, obj) -> dict:
    return {"workspace_id": workspaces.workspace_of(db, obj)}


def _visible(db: Session, user: User, model: type, ident: int, check, message: str):
    obj = workspaces.get(db, user, model, ident)
    # An org-owned row is asked about from another workspace: this answer is how the tab selects its own.
    if (obj is None or isinstance(obj, workspaces.ORG_ROWS) and not workspaces.shows(obj, obj.workspace_id)
            or not check(user, obj)):
        raise HTTPException(404, message)
    return obj


def _workspace_for(db: Session, user: User, match: Match, context: int | None) -> dict:
    return {"workspace_id": workspaces.workspace_for(db, user, match, context)}


@router.get("/matches/{match_id}/workspace")
def match_workspace(db: Session = Depends(get_db), match: Match = Depends(get_match),
                    user: User = Depends(auth.current_user), context: int | None = Depends(current_workspace)):
    return _workspace_for(db, user, match, context)


@router.get("/videos/{video_id}/workspace")
def video_workspace(db: Session = Depends(get_db), video: Video = Depends(get_video),
                    user: User = Depends(auth.current_user), context: int | None = Depends(current_workspace)):
    return _workspace_for(db, user, video.match, context)


@router.get("/clips/{clip_id}/workspace")
def clip_workspace(db: Session = Depends(get_db), clip: Clip = Depends(get_clip),
                   user: User = Depends(auth.current_user), context: int | None = Depends(current_workspace)):
    return _workspace_for(db, user, clip.match, context)


@router.get("/sets/{set_id}/workspace")
def set_workspace(db: Session = Depends(get_db), training_set: TrainingSet = Depends(get_training_set)):
    return _workspace_of(db, training_set)


@router.get("/groups/{group_id}/workspace")
def group_workspace(group_id: int, db: Session = Depends(get_db), user: User = Depends(auth.current_user)):
    return _workspace_of(db, _visible(db, user, TrainingGroup, group_id, permissions.can_view_group,
                                      "Nie ma takiej grupy"))


@router.get("/sheets/{sheet_id}/workspace")
def sheet_workspace(sheet_id: int, db: Session = Depends(get_db), user: User = Depends(auth.current_user)):
    return _workspace_of(db, _visible(db, user, Sheet, sheet_id, permissions.can_view_sheet,
                                      "Nie ma takiego arkusza"))


@router.get("/self-assessments/{self_assessment_id}/workspace")
def self_assessment_workspace(self_assessment_id: int, db: Session = Depends(get_db),
                              user: User = Depends(auth.current_user)):
    return _workspace_of(db, _visible(db, user, SelfAssessment, self_assessment_id,
                                      permissions.can_view_self_assessment, "Nie ma takiej samooceny"))


@router.get("/matches")
def matches(request: Request, response: Response, db: Session = Depends(get_db),
            user: User = auth.require(permissions.can_view),
            workspace_id: int | None = Depends(current_workspace)):
    response.headers["Cache-Control"] = "no-store"
    filters = match_list.parse_filters(request.query_params)
    result = match_list.list_matches(db, filters, user.id, workspace_id=workspace_id)
    return {
        "items": [{**match_data(row.match, row.state, workspace_id),
                   "clips": row.clips, "undescribed": row.undescribed,
                   "has_scoresheet": row.has_scoresheet}
                  for row in result.rows],
        "total": result.total, "page": result.page, "pages": result.pages,
        "levels": leagues.filter_levels(db, workspace_id), "errors": filters.errors,
        "people": options(services.people(db, workspace_id)),
        "groups": options((group.id, group.name) for group in groups.all_groups(db, workspace_id)),
    }


def video_facts(video: Video, user: User, match: Match, *, archived: bool = False, home: bool = True) -> dict:
    """What the classic recordings panel shows beyond the status: progress, expiry, missing quarter marks."""
    job = video.latest_job
    converting = video.status in ("queued", "processing")
    running = converting and job is not None and job.status == "running"
    live = video.status == "ready" and video.purged_at is None
    queue_note = None
    if converting and archived:
        queue_note = "wstrzymane do przywrócenia organizacji"
    elif converting and not running:
        queue_note = "czeka na ffmpeg" if not vid.ffmpeg_available() else "czeka na worker"
    expires = live and video.expires_at and not archived  # the clock stands still in the archive
    return {
        "status_key": video.status,
        "size_mb": round(video.size_bytes / 1048576) if video.size_bytes else None,
        "duration": format_clock(video.duration) if video.duration else None,
        "content": services.content_label(video.content),
        "progress": int(min(max(job.progress, 0), 1) * 100) if running else None,
        "queue_note": queue_note,
        "expires_on": local(video.expires_at, "%d.%m.%Y") if expires else None,
        "expiry_note": retention.video_expiry_note(video) if expires else None,
        "missing_periods": services.missing_periods(video.content, (mark.period for mark in video.marks))
        if home and live and not archived else [],
        "can_download": home and live and bool(video.proxy_path) and permissions.can_download_recording(user, match),
        "download_bytes": video.proxy_bytes,
    }


def _seen_elsewhere(db: Session, user: User, match: Match, context: int | None, officials: list[dict]) -> dict:
    """For a match that another organization sees too: the screen warns before deleting it, whether or not they
    wrote anything, and links no crew profile that would answer 404 here.
    """
    if not sharing.enabled() or len(sharing.shown_to(match)) < 2:
        return {}
    return {"seen_elsewhere": True, "officials": [
        o if o["user_id"] is None or referee_profile.referee_or_none(db, user, o["user_id"], context)
        else {**o, "profile": False} for o in officials]}


@router.get("/matches/{match_id}")
def match_detail(request: Request, response: Response, db: Session = Depends(get_db),
                 match: Match = Depends(get_match), user: User = auth.require(permissions.can_view),
                 context: int | None = Depends(current_workspace)):
    response.headers["Cache-Control"] = "no-store"
    mark_seen(request, db, match_id=match.id)
    viewing = workspaces.viewing(match, context)
    filters = clip_list.parse_filters(request.query_params)
    listed_in = viewing or match.workspace_id  # whose names the people filter reads
    clips, pager = clip_list.select_clip_page(db, filters, workspace_id=listed_in, rows_of=viewing,
                                              match_id=match.id)
    all_clips, undescribed = db.execute(
        select(func.count(), func.coalesce(func.sum(case((Clip.described_at.is_(None), 1), else_=0)), 0))
        .where(Clip.match_id == match.id)).one()
    state = services.match_state(match.videos, services.transcode_queue(db))
    home = sharing.at_home(match, context)
    shares = share.video_shares(db, user, match.videos) if home else {}
    writable = archive.writable(db, match)  # of the match's content; the viewed workspace's rows freeze with it alone
    editing = writable and home
    rows_live = viewing is not None and not archive.is_archived(db, viewing)
    assessing = rows_live and self_assessments.has_form(db, viewing)
    can_upload = editing and permissions.can_upload_to_match(user, match)
    data = match_data(match, state, context)
    return {
        **data,
        **_seen_elsewhere(db, user, match, context, data["officials"]),
        "teams_detail": [{"name": name, "color": color, "hex": color_hex(color)} for name, color in
                         ((match.team_a_name, match.team_a_color), (match.team_b_name, match.team_b_color))],
        "created_by": match.creator.name if match.creator else None,
        "created_on": local(match.created_at, "%d.%m.%Y"),
        "me": user.id,
        "expiry": retention.expiry_note(match.videos),
        "can_edit": editing and permissions.can_edit_match(user, match),
        "can_delete": editing and permissions.can_delete_match(user, match) and not archive.frozen_rows(db, match),
        "can_upload": can_upload,
        "can_describe": editing and permissions.can_manage_clips(user, match),
        "can_comment": rows_live,
        "pending": writable and (any(v.status in ("uploading", "queued", "processing") for v in match.videos)
                                 or any(clip.status in ("new", "queued") for clip in clips)),
        "documents": {
            "can_start_sheet": rows_live and permissions.can_create_sheet(user, viewing)
                               and not any(s.coach_id == user.id and s.workspace_id == viewing for s in match.sheets),
            "can_start_assessment": assessing and permissions.can_fill_self_assessment(user, match, viewing)
                                    and not self_assessments.own_in(match, user, viewing),
            "sheets": [{"id": s.id, "author": s.coach.name, "published": s.is_published,
                        "can_edit": rows_live and permissions.can_edit_sheet(user, s)}
                       for s in sheets.visible_to(user, match, viewing)],
            "assessments": [{"id": s.id, "author": s.author.name, "published": s.is_submitted,
                             "can_edit": assessing and permissions.can_edit_self_assessment(user, s)}
                            for s in self_assessments.visible_to(user, match, viewing)],
            "protocol": {
                "can_manage": editing and permissions.can_manage_scoresheet(user, match),
                "accept": scoresheets.ACCEPT, "max_files": config.SCORESHEET_MAX_FILES,
                "max_bytes": config.SCORESHEET_MAX_BYTES,
                "files": [{"id": file.id, "name": file.original_filename, "size": file.size_bytes,
                           "inline": scoresheets.KINDS[file.content_type].inline if file.content_type in scoresheets.KINDS else False}
                          for file in match.scoresheets],
            },
        },
        "upload": {
            "chunk_bytes": config.UPLOAD_CHUNK_BYTES, "max_bytes": config.UPLOAD_MAX_BYTES,
            "periods": PERIODS, "can_add_notes": permissions.can_manage_clips(user, match),
            "notes_max_chars": config.NOTES_MAX_CHARS,
        } if can_upload else None,
        "videos": [{
            "id": video.id, "name": video.display_name,
            "status": VIDEO_STATUSES.get(video.status, video.status),
            "can_play": video.status == "ready" and not video.purged_at and bool(video.proxy_path),
            "purged": video.purged_at is not None,
            "can_edit": can_upload,
            "can_retry": video.status == "error" and bool(video.original_path) and can_upload,
            "can_delete": editing and permissions.can_delete_video(user, video)
                          and not archive.frozen_rows(db, video),
            "problem": video.error,
            **video_facts(video, user, match, archived=not writable, home=home),
            "sharing": {
                "can_create": writable,
                "days": config.SHARE_DAYS, "default_days": config.SHARE_DEFAULT_DAYS,
                "expires": local(video.expires_at) if video.expires_at else None,
                "links": [{
                    "id": link.id, "expiry": local(link.expires_at), "views": link.view_count,
                    "creator": link.creator.name if link.creator else None,
                    "can_revoke": permissions.can_revoke_share(user, link),
                } for link in shares[video.id]],
            } if video.id in shares else None,
        } for video in match.videos],
        "clips": {
            "items": [{**clip_summary(clip), "shareable": editing and share.offerable(user, clip)}
                      for clip in clips],
            "page": pager.page, "pages": pager.pages, "total": pager.total,
            "tag_choices": [{**tag_data(item), "description": item.description} for item in tags.ordered(db)],
            "tag_ids": [str(tag_id) for tag_id in filters.tag_ids],
            "all_total": all_clips, "undescribed": undescribed,
            "filters": {"person": filters.person, "category_id": str(filters.category_id or ""),
                        "period": filters.period, "described": filters.described, "rating": filters.rating},
            "options": {
                "person": options([*clip_list.match_people(db, match, listed_in), (clip_list.TEAM, "Cały zespół")]),
                "category_id": options((c.id, c.name) for c in services.all_categories(db)),
                "period": options([*((period, period) for period in PERIODS), (clip_list.NO_PERIOD, "Nieustalona")]),
                "described": options([(clip_list.DESCRIBED_YES, "Opisane"), (clip_list.DESCRIBED_NO, "Nieopisane")]),
                "rating": options(clip_list.RATING_CHOICES),
            },
            "share_days": config.SHARE_DAYS, "share_limit": config.SHARE_MAX_CLIPS,
        },
    }
