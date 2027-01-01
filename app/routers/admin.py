from __future__ import annotations

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import JSONResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from app import (accounts, activity, archive, audit, audit_log, categories, config, disk, leagues, members,
                 permissions, retention, services, sheet_elements, tags, uploads, workspaces)
from app.auth import require
from app.db import get_db
from app.loaders import current_workspace
from app.models import (USER_ROLES, VIDEO_STATUSES, Category, League, Sheet, SheetElement, Tag, User, Video, Workspace,
                        WorkspaceMember)
from app.pagination import parse_page
from app.textutil import format_clock
from app.timeutil import ago, local

router = APIRouter(prefix="/admin")
admin_only = require(permissions.can_manage_users)
workspaces_admin = require(permissions.can_manage_workspaces)
categories_admin = require(permissions.can_manage_categories)
sheet_elements_admin = require(permissions.can_manage_sheet_elements)
leagues_admin = require(permissions.can_manage_leagues)
tags_admin = require(permissions.can_manage_tags)
retention_admin = require(permissions.can_manage_retention)
audit_admin = require(permissions.can_view_audit)
activity_admin = require(permissions.can_view_activity)


def _json(data: dict, status_code: int = 200):
    return JSONResponse(data, status_code=status_code,
                        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})


def _notice(url: str, notice: str = ""):
    return _json({"notice": notice, "target": url})


def options(choices) -> list[dict[str, str]]:
    return [{"value": str(value), "label": label} for value, label in choices]


def shown_matches(workspace_id: int | None = Depends(current_workspace)):
    """The matches whose content the usage counts of the shared dictionaries are about."""
    return workspaces.match_ids(workspace_id)


def shown_sheets(workspace_id: int | None = Depends(current_workspace)):
    """The same for sheet elements: sheets follow their own workspace."""
    return select(Sheet.id).where(Sheet.workspace_id == workspace_id,
                                  Sheet.match_id.in_(workspaces.match_ids(workspace_id)))


def _dictionary_row(item, used: dict, everywhere: dict) -> dict:
    """`used_elsewhere` hides the delete button where the shown count alone would offer it."""
    here = used.get(item.id, 0)
    return {"id": item.id, "name": item.name, "active": item.is_active, "used": here,
            "used_elsewhere": everywhere.get(item.id, 0) > here}


@router.get("")
def admin_home(db: Session = Depends(get_db), user: User = require(permissions.can_access_admin)):
    sections = [
        ("users", "Użytkownicy", permissions.can_manage_users),
        ("workspaces", "Organizacje", permissions.can_manage_workspaces),
        ("categories", "Kategorie klipów", permissions.can_manage_categories),
        ("sheet-elements", "Elementy arkusza", permissions.can_manage_sheet_elements),
        ("leagues", "Ligi", permissions.can_manage_leagues),
        ("tags", "Tagi", permissions.can_manage_tags),
        ("retention", "Retencja i dysk", permissions.can_manage_retention),
        ("activity", "Trwające", permissions.can_view_activity),
        ("audit", "Dziennik", permissions.can_view_audit),
    ]
    rejected = len(disk.recent_rejections(db)) if permissions.can_manage_retention(user) else 0
    return _json({"sections": [{"id": key, "label": label} for key, label, check in sections if check(user)],
                  "rejected": rejected, "warn_days": config.REJECTION_WARN_DAYS})


def _invite_url(request: Request, token: str) -> str:
    base = config.PUBLIC_URL or str(request.base_url).rstrip("/")
    return f"{base}/set-password/{token}"


def users_workspace(db: Session = Depends(get_db),
                    workspace_id: int | None = Depends(current_workspace)) -> int | None:
    """Where the Users page reads and writes coach and referee roles: the current workspace, or the first live one
    while the current one is archived, so that accounts can still be set up. None when there is no live one.
    """
    if workspace_id is None:
        raise HTTPException(403, workspaces.NO_WORKSPACE_MESSAGE)
    return workspaces.default_live(db) if archive.is_archived(db, workspace_id) else workspace_id


def _editable_roles(user: User, workspace_id: int | None) -> list[str]:
    """What "Zapisz role" writes: the global admin role and the roles stored in the administrator's workspace."""
    member = user.membership(workspace_id)
    stored = member.roles if member and member.status == "active" else set()
    return sorted(({"admin"} if user.is_admin else set()) | stored)


def _users_page(db: Session, workspace_id: int | None, current_id: int | None):
    users = db.scalars(select(User).options(selectinload(User.member_rows))
                       .order_by(User.is_active.desc(), User.name)).all()
    return _json({
        "items": [{"id": user.id, "name": user.name, "email": user.email,
                   "roles": _editable_roles(user, workspace_id),
                   "active": user.is_active, "has_password": user.password_hash is not None} for user in users],
        "roles": [{"value": key, "label": label} for key, label in USER_ROLES.items()],
        "invite": None,
        "workspace": db.get(Workspace, workspace_id).name if workspace_id is not None else None,
        "current_archived": archive.is_archived(db, current_id),
    })


def _get_user(db: Session, user_id: int) -> User:
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(404, "Nie ma takiego użytkownika")
    return user


@router.get("/users")
def users_page(db: Session = Depends(get_db), _admin: User = admin_only,
               workspace_id: int | None = Depends(users_workspace),
               current_id: int | None = Depends(current_workspace)):
    return _users_page(db, workspace_id, current_id)


@router.post("/users")
def create_user(request: Request, db: Session = Depends(get_db), admin: User = admin_only,
                workspace_id: int | None = Depends(users_workspace),
                email: str = Form(""), name: str = Form(""), roles: list[str] = Form(default=[])):
    try:
        user = accounts.create_user(db, email=email, name=name, roles=roles, workspace_id=workspace_id)
    except accounts.AccountError as exc:
        db.rollback()
        raise HTTPException(422, str(exc)) from exc
    token = accounts.create_invite(db, user, "activate", admin)
    return _json({"invite": _invite_url(request, token)}, 201)


@router.post("/users/{user_id}/roles")
def update_roles(user_id: int, db: Session = Depends(get_db), admin: User = admin_only,
                 workspace_id: int | None = Depends(users_workspace), roles: list[str] = Form(default=[])):
    user = _get_user(db, user_id)
    try:
        accounts.update_roles(db, user, roles, workspace_id=workspace_id)
    except accounts.AccountError as exc:
        db.rollback()
        raise HTTPException(422, str(exc)) from exc
    if not permissions.can_manage_users(admin):  # an admin who removed their own role may no longer see the list
        return _notice("/")
    return _notice("/admin/users", f"Zapisano role: {user.name}.")


@router.post("/users/{user_id}/active")
def set_active(user_id: int, db: Session = Depends(get_db), _admin: User = admin_only, active: int = Form(0)):
    user = _get_user(db, user_id)
    try:
        accounts.set_active(db, user, bool(active))
    except accounts.AccountError as exc:
        raise HTTPException(422, str(exc)) from exc
    return _notice("/admin/users", f"Konto {user.name} jest teraz {'aktywne' if user.is_active else 'nieaktywne'}.")


@router.post("/users/{user_id}/invite")
def new_link(request: Request, user_id: int, db: Session = Depends(get_db), admin: User = admin_only):
    """The previous unused link is invalidated in this request."""
    user = _get_user(db, user_id)
    if not user.is_active:
        raise HTTPException(422, "Konto jest nieaktywne — najpierw je aktywuj.")
    purpose = "reset" if user.password_hash else "activate"
    token = accounts.create_invite(db, user, purpose, admin)
    return _json({"invite": _invite_url(request, token)})


@router.get("/workspaces")
def workspaces_page(db: Session = Depends(get_db), _admin: User = workspaces_admin):
    counts = dict(db.execute(select(WorkspaceMember.workspace_id, func.count())
                             .where(WorkspaceMember.status == "active").group_by(WorkspaceMember.workspace_id)).all())
    rows = db.execute(select(Workspace, User.name).outerjoin(User, User.id == Workspace.coordinator_id)
                      .order_by(Workspace.name, Workspace.id))
    return _json({"items": [{"id": workspace.id, "name": workspace.name, "coordinator": coordinator,
                             "members": counts.get(workspace.id, 0), "archived": workspace.archived_at is not None,
                             "self_assessment_form": workspace.self_assessment_form}
                            for workspace, coordinator in rows],
                  "name_max": members.NAME_MAX})


@router.post("/workspaces")
def create_workspace(request: Request, db: Session = Depends(get_db), _admin: User = workspaces_admin,
                     name: str = Form("")):
    try:
        workspace = members.create_workspace(db, name)
    except members.MemberError as exc:
        raise HTTPException(422, str(exc)) from exc
    audit.annotate(request, target=f"workspace {workspace.id}")
    return _json({"id": workspace.id}, 201)


def _get_category(db: Session, category_id: int) -> Category:
    category = db.get(Category, category_id)
    if category is None:
        raise HTTPException(404, "Nie ma takiej kategorii")
    return category


def _categories_page(db: Session, within):
    used, everywhere = categories.usage_counts(db, within=within), categories.usage_counts(db)
    return _json({
        "groups": categories.available_groups(db),
        "items": [{**_dictionary_row(category, used, everywhere), "group": group,
                   "aliases": ", ".join(category.alias_list), "protected": category.is_custom}
                  for group, items in categories.grouped(db) for category in items],
    })


@router.get("/categories")
def categories_page(db: Session = Depends(get_db), _admin: User = categories_admin, within=Depends(shown_matches)):
    return _categories_page(db, within)


@router.post("/categories")
def create_category(db: Session = Depends(get_db), _admin: User = categories_admin,
                    name: str = Form(""), group: str = Form(""), aliases: str = Form("")):
    try:
        category = categories.create(db, name, group, aliases)
    except categories.CategoryError as exc:
        db.rollback()
        raise HTTPException(exc.status_code, str(exc)) from exc
    return _notice("/admin/categories", f"Dodano kategorię „{category.name}”.")


@router.post("/categories/{category_id}/update")
def update_category(category_id: int, db: Session = Depends(get_db), _admin: User = categories_admin,
                    name: str = Form(""), group: str = Form(""), aliases: str = Form("")):
    category = _get_category(db, category_id)
    try:
        categories.update(db, category, name, group, aliases)
    except categories.CategoryError as exc:
        db.rollback()
        raise HTTPException(exc.status_code, str(exc)) from exc
    return _notice("/admin/categories", f"Zapisano kategorię „{category.name}”.")


@router.post("/categories/{category_id}/active")
def set_category_active(category_id: int, db: Session = Depends(get_db), _admin: User = categories_admin,
                        active: int = Form(0)):
    category = _get_category(db, category_id)
    try:
        categories.set_active(db, category, bool(active))
    except categories.CategoryError as exc:
        db.rollback()
        raise HTTPException(exc.status_code, str(exc)) from exc
    return _notice("/admin/categories", f"Kategoria „{category.name}” jest teraz "
                                        f"{'aktywna' if category.is_active else 'nieaktywna'}.")


@router.post("/categories/{category_id}/move")
def move_category(category_id: int, db: Session = Depends(get_db), _admin: User = categories_admin,
                  direction: str = Form("")):
    category = _get_category(db, category_id)
    try:
        categories.move(db, category, direction)
    except categories.CategoryError as exc:
        db.rollback()
        raise HTTPException(exc.status_code, str(exc)) from exc
    return _notice("/admin/categories")


@router.post("/categories/{category_id}/delete")
def delete_category(category_id: int, db: Session = Depends(get_db), _admin: User = categories_admin,
                    within=Depends(shown_matches)):
    category = _get_category(db, category_id)
    name = category.name
    try:
        categories.delete(db, category, within=within)
    except categories.CategoryError as exc:
        db.rollback()
        raise HTTPException(exc.status_code, str(exc)) from exc
    return _notice("/admin/categories", f"Usunięto kategorię „{name}”.")


def _get_element(db: Session, element_id: int) -> SheetElement:
    element = db.get(SheetElement, element_id)
    if element is None:
        raise HTTPException(404, "Nie ma takiego elementu")
    return element


def _element_action(db: Session, action, notice: str):
    try:
        action()
    except sheet_elements.SheetElementError as exc:
        db.rollback()
        raise HTTPException(exc.status_code, str(exc)) from exc
    return _notice("/admin/sheet-elements", notice)


@router.get("/sheet-elements")
def sheet_elements_page(db: Session = Depends(get_db), _admin: User = sheet_elements_admin,
                        within=Depends(shown_sheets)):
    used, everywhere = sheet_elements.usage_counts(db, within=within), sheet_elements.usage_counts(db)
    return _json({"items": [_dictionary_row(item, used, everywhere) for item in sheet_elements.ordered(db)]})


@router.post("/sheet-elements")
def create_sheet_element(db: Session = Depends(get_db), _admin: User = sheet_elements_admin, name: str = Form("")):
    return _element_action(db, lambda: sheet_elements.create(db, name), "Dodano element arkusza.")


@router.post("/sheet-elements/{element_id}/update")
def update_sheet_element(element_id: int, db: Session = Depends(get_db), _admin: User = sheet_elements_admin,
                         name: str = Form("")):
    element = _get_element(db, element_id)
    return _element_action(db, lambda: sheet_elements.rename(db, element, name),
                           "Zapisano nazwę elementu (istniejące arkusze zostają bez zmian).")


@router.post("/sheet-elements/{element_id}/active")
def set_sheet_element_active(element_id: int, db: Session = Depends(get_db),
                             _admin: User = sheet_elements_admin, active: int = Form(0)):
    element = _get_element(db, element_id)
    return _element_action(db, lambda: sheet_elements.set_active(db, element, bool(active)),
                           f"Element „{element.name}” jest teraz {'aktywny' if active else 'nieaktywny'}.")


@router.post("/sheet-elements/{element_id}/move")
def move_sheet_element(element_id: int, db: Session = Depends(get_db), _admin: User = sheet_elements_admin,
                       direction: str = Form("")):
    element = _get_element(db, element_id)
    return _element_action(db, lambda: sheet_elements.move(db, element, direction), "")


@router.post("/sheet-elements/{element_id}/delete")
def delete_sheet_element(element_id: int, db: Session = Depends(get_db), _admin: User = sheet_elements_admin,
                         within=Depends(shown_sheets)):
    element = _get_element(db, element_id)
    name = element.name
    return _element_action(db, lambda: sheet_elements.delete(db, element, within=within), f"Usunięto element „{name}”.")


def _get_league(db: Session, league_id: int) -> League:
    league = db.get(League, league_id)
    if league is None:
        raise HTTPException(404, "Nie ma takiej ligi")
    return league


def _league_action(db: Session, action, notice: str | None = None):
    try:
        result = action()
    except leagues.LeagueError as exc:
        db.rollback()
        raise HTTPException(exc.status_code, str(exc)) from exc
    return _notice("/admin/leagues", notice(result) if callable(notice) else notice or "")


@router.get("/leagues")
def leagues_page(db: Session = Depends(get_db), _admin: User = leagues_admin, within=Depends(shown_matches)):
    used, clips = (leagues.usage_counts(db, standalone=alone, within=within) for alone in (False, True))
    all_used, all_clips = (leagues.usage_counts(db, standalone=alone) for alone in (False, True))
    return _json({"items": [{
        "id": item.id, "name": item.name, "active": item.is_active,
        "used": used.get(item.name, 0), "clips": clips.get(item.name, 0),
        "used_elsewhere": (all_used.get(item.name, 0) > used.get(item.name, 0)
                           or all_clips.get(item.name, 0) > clips.get(item.name, 0)),
    } for item in leagues.ordered(db)]})


@router.post("/leagues")
def create_league(db: Session = Depends(get_db), _admin: User = leagues_admin, name: str = Form("")):
    return _league_action(db, lambda: leagues.create(db, name), lambda league: f"Dodano ligę „{league.name}”.")


def _renamed_notice(result: leagues.Renamed) -> str:
    if result.merged:
        return f"Połączono z ligą „{result.league.name}” — przeniesiono mecze: {result.moved_matches}."
    return f"Zapisano ligę „{result.league.name}” (zmieniono mecze: {result.moved_matches})."


@router.post("/leagues/{league_id}/update")
def update_league(league_id: int, db: Session = Depends(get_db), _admin: User = leagues_admin,
                  name: str = Form(""), merge: int = Form(0), within=Depends(shown_matches)):
    league = _get_league(db, league_id)
    return _league_action(db, lambda: leagues.rename(db, league, name, merge=bool(merge), within=within),
                          _renamed_notice)


@router.post("/leagues/{league_id}/active")
def set_league_active(league_id: int, db: Session = Depends(get_db), _admin: User = leagues_admin,
                      active: int = Form(0)):
    league = _get_league(db, league_id)
    return _league_action(db, lambda: leagues.set_active(db, league, bool(active)),
                          f"Liga „{league.name}” jest teraz {'aktywna' if active else 'nieaktywna'}.")


@router.post("/leagues/{league_id}/move")
def move_league(league_id: int, db: Session = Depends(get_db), _admin: User = leagues_admin,
                direction: str = Form("")):
    league = _get_league(db, league_id)
    return _league_action(db, lambda: leagues.move(db, league, direction))


@router.post("/leagues/{league_id}/delete")
def delete_league(league_id: int, db: Session = Depends(get_db), _admin: User = leagues_admin,
                  within=Depends(shown_matches)):
    league = _get_league(db, league_id)
    name = league.name
    return _league_action(db, lambda: leagues.delete(db, league, within=within), f"Usunięto ligę „{name}”.")


def _get_tag(db: Session, tag_id: int) -> Tag:
    tag = db.get(Tag, tag_id)
    if tag is None:
        raise HTTPException(404, "Nie ma takiego tagu")
    return tag


def _tag_action(db: Session, action, notice: str | None = None):
    try:
        result = action()
    except tags.TagError as exc:
        db.rollback()
        raise HTTPException(exc.status_code, str(exc)) from exc
    return _notice("/admin/tags", notice(result) if callable(notice) else notice or "")


@router.get("/tags")
def tags_page(db: Session = Depends(get_db), _admin: User = tags_admin, within=Depends(shown_matches)):
    used, everywhere = tags.usage_counts(db, within=within), tags.usage_counts(db)
    return _json({
        "items": [{"id": tag.id, "code": tag.code, "name": tag.name, "description": tag.description,
                   "used": used.get(tag.id, 0), "used_elsewhere": everywhere.get(tag.id, 0) > used.get(tag.id, 0)}
                  for tag in tags.ordered(db)],
        "limits": {"code": tags.CODE_MAX, "name": tags.NAME_MAX, "description": tags.DESCRIPTION_MAX},
    })


@router.post("/tags")
def create_tag(db: Session = Depends(get_db), _admin: User = tags_admin,
               code: str = Form(""), name: str = Form(""), description: str = Form("")):
    return _tag_action(db, lambda: tags.create(db, code, name, description),
                       lambda tag: f"Dodano tag {tag.code} — {tag.name}.")


@router.post("/tags/{tag_id}/update")
def update_tag(tag_id: int, db: Session = Depends(get_db), _admin: User = tags_admin,
               code: str = Form(""), name: str = Form(""), description: str = Form("")):
    tag = _get_tag(db, tag_id)
    return _tag_action(db, lambda: tags.update(db, tag, code, name, description),
                       lambda tag: f"Zapisano tag {tag.code}.")


@router.post("/tags/{tag_id}/move")
def move_tag(tag_id: int, db: Session = Depends(get_db), _admin: User = tags_admin, direction: str = Form("")):
    tag = _get_tag(db, tag_id)
    return _tag_action(db, lambda: tags.move(db, tag, direction))


@router.post("/tags/{tag_id}/delete")
def delete_tag(tag_id: int, db: Session = Depends(get_db), _admin: User = tags_admin,
               within=Depends(shown_matches)):
    tag = _get_tag(db, tag_id)
    code = tag.code
    here = tags.usage_counts(db, within=within).get(tag.id, 0)

    def notice(removed: int) -> str:
        if removed > here:
            return f"Usunięto tag {code} (zdjęty z klipów: {here}, a także z klipów w innych organizacjach)."
        return f"Usunięto tag {code}" + (f" (zdjęty z klipów: {removed})." if removed else ".")

    return _tag_action(db, lambda: tags.delete(db, tag), notice)


@router.get("/retention")
def retention_page(request: Request, db: Session = Depends(get_db), _admin: User = retention_admin):
    last_run, last_summary = retention.last_run(db)
    rows, pager = disk.video_rows(db, parse_page(request.query_params.get("page")))
    usage = disk.usage(db)
    return _json({
        "days": services.retention_days(db), "min": config.RETENTION_DAYS_MIN, "max": config.RETENTION_DAYS_MAX,
        "warn_days": config.REJECTION_WARN_DAYS,
        "page": pager.page, "pages": pager.pages, "total": pager.total,
        "last_run": local(last_run), "last_summary": last_summary,
        "usage": {
            "drafts": usage.drafts, "originals": usage.originals + usage.partial, "clips": usage.clips,
            "free": usage.free, "total": usage.total, "reserved": usage.reserved, "acceptable": usage.acceptable,
        },
        "rejections": [{
            "id": row.id, "date": local(row.created_at), "name": row.user.name if row.user else "",
            "filename": row.filename, "size": row.size_bytes, "free": row.free_bytes,
        } for row in disk.recent_rejections(db)],
        "items": [{
            "id": row.video.id, "name": row.video.display_name,
            "match_id": None if row.video.match.standalone else row.video.match_id,
            "match": row.video.match.title, "status": VIDEO_STATUSES.get(row.video.status, row.video.status),
            "uploaded": local(row.video.created_at), "expires": local(row.video.expires_at),
            "size": row.size, "clips": row.clips, "pending": row.pending, "blocker": row.blocker,
        } for row in rows],
    })


@router.post("/retention")
def save_retention(db: Session = Depends(get_db), _admin: User = retention_admin,
                   days: str = Form(""), recalculate: int = Form(0)):
    try:
        value = retention.parse_retention_days(days)
    except retention.RetentionError as exc:
        raise HTTPException(422, str(exc)) from exc
    change = retention.set_retention_days(db, value, bool(recalculate))
    notice = f"Zapisano: pełne nagranie jest przechowywane {value} dni od wgrania (dotyczy nowych nagrań)."
    if recalculate:
        notice = (f"Zapisano: {value} dni. Przeliczono termin {change.recalculated} istniejących nagrań"
                  + (f"; {change.overdue} jest już po nowym terminie i zostanie usunięte przy najbliższym "
                     "sprzątaniu (workera)." if change.overdue else "."))
    return _notice("/admin/retention", notice)


@router.post("/videos/{video_id}/purge")
def purge_video(video_id: int, db: Session = Depends(get_db), _admin: User = retention_admin):
    video = db.get(Video, video_id)
    if video is None:
        raise HTTPException(404, "Nie ma takiego nagrania")
    name = f"{video.match.title} — {video.display_name}"
    try:
        retention.purge_video(db, video)
    except retention.PurgeError as exc:
        db.rollback()
        raise HTTPException(409, f"Nie usunięto nagrania „{name}”: {exc}") from exc
    return _notice("/admin/retention", f"Usunięto pełne nagranie „{name}”. Klipy zostają.")


@router.post("/retention/rejections/clear")
def clear_rejections(db: Session = Depends(get_db), _admin: User = retention_admin):
    removed = uploads.clear_rejections(db)
    return _notice("/admin/retention", f"Wyczyszczono listę odrzuconych uploadów ({removed}).")


@router.post("/retention/rejections/{rejection_id}/delete")
def delete_rejection(rejection_id: int, db: Session = Depends(get_db), _admin: User = retention_admin):
    if not uploads.delete_rejection(db, rejection_id):
        raise HTTPException(404, "Nie ma takiego wpisu")
    return _notice("/admin/retention", "Usunięto wpis o odrzuconym uploadzie.")


def _job_json(row: activity.JobRow, now) -> dict:
    return {
        "id": row.job.id, "kind": row.kind, "name": row.name, "match_id": row.match_id, "match": row.match_title,
        "owner": row.owner, "state": row.job.status, "percent": row.percent, "since": local(row.since, "%H:%M"),
        "seconds": format_clock(row.seconds), "held": row.held,
        "finished": local(row.job.finished_at, "%d.%m. %H:%M") if row.job.finished_at else "",
        "error": (row.job.error or "—")[:200] + ("…" if len(row.job.error or "") > 200 else ""),
    }


def _activity_json(db: Session) -> dict:
    snap = activity.snapshot(db)
    now, room = snap["now"], snap["room"]
    return {
        "room": {"free": room.free, "reserved": room.reserved, "acceptable": room.acceptable},
        "worker": {"state": snap["worker_state"], "label": snap["worker_label"]},
        "workers": snap["workers"],
        "idle_minutes": snap["idle_minutes"], "failure_days": snap["failure_days"],
        "uploads": [{
            "handle": u.handle, "user": u.user_name, "match_id": u.match_id, "match": u.match_title,
            "filename": u.filename, "size": u.size, "offset": u.offset, "percent": u.percent, "speed": u.speed,
            "updated": ago(u.updated_at, now), "idle": u.idle, "reserved": u.reserved,
            "expires": local(u.expires_at, "%d.%m. %H:%M"), "archived": u.archived,
        } for u in snap["upload_rows"]],
        "jobs": [_job_json(row, now) for row in (*snap["running_jobs"], *snap["waiting_jobs"])],
        "failures": [_job_json(row, now) for row in snap["failed_jobs"]],
    }


@router.get("/activity")
def activity_page(db: Session = Depends(get_db), _admin: User = activity_admin):
    return _json(_activity_json(db))


@router.post("/activity/uploads/cancel")
def cancel_upload(request: Request, db: Session = Depends(get_db), _admin: User = activity_admin,
                  upload_id: str = Form("")):
    """`upload_id` is the page's opaque handle (`activity.handle`), never the tus id. A running PATCH of the
    same upload is not waited for: its next write finds the row gone and ends with 404.
    """
    up = activity.find_running_upload(db, upload_id)
    if up is None:
        return _notice("/admin/activity", "To wgrywanie już się zakończyło albo zostało przerwane.")
    owner = db.get(User, up.user_id)
    audit.annotate(request, target=f"match {up.match_id}, user {up.user_id}" if up.match_id else f"user {up.user_id}")
    name = up.filename
    uploads.discard(db, up)
    return _notice(
        "/admin/activity", f"Przerwano wgrywanie pliku „{name}” ({owner.name if owner else 'konto usunięte'}). "
                           "Zarezerwowane miejsce zostało zwolnione.")


@router.get("/audit")
def audit_page(request: Request, db: Session = Depends(get_db), _admin: User = audit_admin):
    filters = audit_log.parse_filters(request.query_params)
    rows, pager = audit_log.events(db, filters)
    return _json({
        "items": [{
            "id": e.id, "time": local(e.created_at, "%d.%m.%Y %H:%M:%S"), "user": e.user_label,
            "user_deleted": bool(e.user_label and not e.user_id), "label": e.label, "action": e.action,
            "target": audit.describe_target(e.target) if e.target else "", "status": e.status_code,
            "ip": e.ip,
        } for e in rows],
        "page": pager.page, "pages": pager.pages, "total": pager.total, "keep_days": config.AUDIT_KEEP_DAYS,
        "notes": filters.notes,
        "filters": {"user": str(filters.user_id or ""), "action": filters.action,
                    "errors": filters.errors_only, "period": filters.period,
                    "date_from": filters.date_from.isoformat() if filters.date_from else "",
                    "date_to": filters.date_to.isoformat() if filters.date_to else ""},
        "users": options(audit_log.user_choices(db)), "actions": options(audit_log.action_choices(db)),
        "periods": options((key, label) for key, (label, _) in audit_log.PERIODS.items()),
    })
