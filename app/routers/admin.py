from __future__ import annotations

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import (accounts, activity, audit, audit_log, categories, config, disk, flash, leagues, permissions, retention, services,
                 sheet_elements, tags, uploads)
from app.auth import require
from app.db import get_db
from app.models import USER_ROLES, VIDEO_STATUSES, Category, League, SheetElement, Tag, User, Video
from app.pagination import parse_page
from app.textutil import format_clock
from app.timeutil import ago, local
from app.web import render

router = APIRouter(prefix="/admin")
admin_only = require(permissions.can_manage_users)
categories_admin = require(permissions.can_manage_categories)
sheet_elements_admin = require(permissions.can_manage_sheet_elements)
leagues_admin = require(permissions.can_manage_leagues)
tags_admin = require(permissions.can_manage_tags)
retention_admin = require(permissions.can_manage_retention)
audit_admin = require(permissions.can_view_audit)
activity_admin = require(permissions.can_view_activity)


def _json(data: dict, status_code: int = 200, error: str | None = None):
    if error:
        raise HTTPException(status_code, error)
    return JSONResponse(data, status_code=status_code,
                        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})


def _notice(request: Request, url: str, notice: str = ""):
    if request.headers.get("accept") == "application/json":
        return _json({"notice": notice, "target": url})
    return flash.redirect_with_notice(url, notice)


def options(choices) -> list[dict[str, str]]:
    return [{"value": str(value), "label": label} for value, label in choices]


def _dictionary_row(item, used: dict) -> dict:
    return {"id": item.id, "name": item.name, "active": item.is_active, "used": used.get(item.id, 0)}


def render_admin(request: Request, db: Session, template: str, status_code: int = 200,
                 notice: str | None = None, **context):
    response = render(request, template, status_code=status_code, notice=notice or flash.read_notice(request),
                      rejected_count=len(disk.recent_rejections(db)), warn_days=config.REJECTION_WARN_DAYS,
                      **context)
    flash.clear_notice(request, response)
    return response


@router.get("")
def admin_home(request: Request, db: Session = Depends(get_db), user: User = require(permissions.can_access_admin)):
    if request.headers.get("accept") == "application/json":
        sections = [
            ("users", "Użytkownicy", permissions.can_manage_users),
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
    return RedirectResponse(permissions.admin_home_url(user), status_code=303)


def _invite_url(request: Request, token: str) -> str:
    base = config.PUBLIC_URL or str(request.base_url).rstrip("/")
    return f"{base}/set-password/{token}"


def _page(request: Request, db: Session, *, status_code: int = 200, error: str | None = None,
          invite_link: str | None = None, invite_for: User | None = None, notice: str | None = None,
          new_values: dict | None = None, roles_edit: dict[int, set[str]] | None = None):
    """Shows the invite link once, with `Cache-Control: no-store`."""
    if invite_link is None and request.method == "GET" and (pending := flash.read_invite(request)):
        invite_for = db.get(User, pending[0])
        invite_link = _invite_url(request, pending[1]) if invite_for else None
    users = db.scalars(select(User).order_by(User.is_active.desc(), User.name)).all()
    if request.headers.get("accept") == "application/json":
        response = _json({
            "items": [{"id": user.id, "name": user.name, "email": user.email, "roles": sorted(user.roles),
                       "active": user.is_active, "has_password": user.password_hash is not None} for user in users],
            "roles": [{"value": key, "label": label} for key, label in USER_ROLES.items()],
            "invite": invite_link,
        }, status_code, error)
        if invite_link:
            flash.clear_invite(request, response)
        return response
    response = render_admin(request, db, "admin_users.html", status_code=status_code, users=users, error=error,
                            invite_link=invite_link, invite_for=invite_for, notice=notice,
                            new_values=new_values or {"name": "", "email": "", "roles": ["referee"]},
                            roles_edit=roles_edit or {})
    flash.clear_invite(request, response)
    if invite_link:
        response.headers["Cache-Control"] = "no-store"
    return response


def _get_user(db: Session, user_id: int) -> User:
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(404, "Nie ma takiego użytkownika")
    return user


@router.get("/users")
def users_page(request: Request, db: Session = Depends(get_db), _admin: User = admin_only):
    return _page(request, db)


@router.post("/users")
def create_user(request: Request, db: Session = Depends(get_db), admin: User = admin_only,
                email: str = Form(""), name: str = Form(""), roles: list[str] = Form(default=[])):
    try:
        user = accounts.create_user(db, email=email, name=name, roles=roles)
    except accounts.AccountError as exc:
        db.rollback()
        return _page(request, db, status_code=422, error=str(exc),
                     new_values={"name": name, "email": email, "roles": roles})
    token = accounts.create_invite(db, user, "activate", admin)
    if request.headers.get("accept") == "application/json":
        return _json({"invite": _invite_url(request, token)}, 201)
    return flash.redirect_with_invite("/admin/users", user.id, token)


@router.post("/users/{user_id}/roles")
def update_roles(request: Request, user_id: int, db: Session = Depends(get_db),
                 admin: User = admin_only, roles: list[str] = Form(default=[])):
    user = _get_user(db, user_id)
    try:
        accounts.update_roles(db, user, roles)
    except accounts.AccountError as exc:
        db.rollback()
        return _page(request, db, status_code=422, error=str(exc), roles_edit={user_id: set(roles)})
    if not permissions.can_manage_users(admin):  # an admin who removed their own role may no longer see the list
        return _notice(request, "/")
    return _notice(request, "/admin/users", f"Zapisano role: {user.name}.")


@router.post("/users/{user_id}/active")
def set_active(request: Request, user_id: int, db: Session = Depends(get_db),
               _admin: User = admin_only, active: int = Form(0)):
    user = _get_user(db, user_id)
    try:
        accounts.set_active(db, user, bool(active))
    except accounts.AccountError as exc:
        return _page(request, db, status_code=422, error=str(exc))
    return _notice(request, "/admin/users",
                   f"Konto {user.name} jest teraz {'aktywne' if user.is_active else 'nieaktywne'}.")


@router.post("/users/{user_id}/invite")
def new_link(request: Request, user_id: int, db: Session = Depends(get_db),
             admin: User = admin_only):
    """The previous unused link is invalidated in this request, so refreshing the page after the
    redirect (GET) generates nothing again.
    """
    user = _get_user(db, user_id)
    if not user.is_active:
        return _page(request, db, status_code=422, error="Konto jest nieaktywne — najpierw je aktywuj.")
    purpose = "reset" if user.password_hash else "activate"
    token = accounts.create_invite(db, user, purpose, admin)
    if request.headers.get("accept") == "application/json":
        return _json({"invite": _invite_url(request, token)})
    return flash.redirect_with_invite("/admin/users", user.id, token)


def _get_category(db: Session, category_id: int) -> Category:
    category = db.get(Category, category_id)
    if category is None:
        raise HTTPException(404, "Nie ma takiej kategorii")
    return category


def _categories_page(request: Request, db: Session, *, status_code: int = 200, error: str | None = None,
                     notice: str | None = None, new_values: dict | None = None,
                     edit_values: dict[int, dict] | None = None):
    if request.headers.get("accept") == "application/json":
        used = categories.usage_counts(db)
        return _json({
            "groups": categories.available_groups(db),
            "items": [{**_dictionary_row(category, used), "group": group,
                       "aliases": ", ".join(category.alias_list), "protected": category.is_custom}
                      for group, items in categories.grouped(db) for category in items],
        }, status_code, error)
    return render_admin(
        request, db, "admin_categories.html", status_code=status_code, error=error, notice=notice,
        groups=categories.grouped(db), group_names=categories.available_groups(db),
        used=categories.usage_counts(db),
        new_values=new_values or {"name": "", "group": categories.GROUPS[0], "aliases": ""},
        edit_values=edit_values or {})


@router.get("/categories")
def categories_page(request: Request, db: Session = Depends(get_db), _admin: User = categories_admin):
    return _categories_page(request, db)


@router.post("/categories")
def create_category(request: Request, db: Session = Depends(get_db), _admin: User = categories_admin,
                    name: str = Form(""), group: str = Form(""), aliases: str = Form("")):
    try:
        category = categories.create(db, name, group, aliases)
    except categories.CategoryError as exc:
        db.rollback()
        return _categories_page(request, db, status_code=exc.status_code, error=str(exc),
                                new_values={"name": name, "group": group, "aliases": aliases})
    return _notice(request, "/admin/categories", f"Dodano kategorię „{category.name}”.")


@router.post("/categories/{category_id}/update")
def update_category(request: Request, category_id: int, db: Session = Depends(get_db),
                    _admin: User = categories_admin, name: str = Form(""), group: str = Form(""),
                    aliases: str = Form("")):
    category = _get_category(db, category_id)
    try:
        categories.update(db, category, name, group, aliases)
    except categories.CategoryError as exc:
        db.rollback()
        return _categories_page(request, db, status_code=exc.status_code, error=str(exc),
                                edit_values={category_id: {"name": name, "group": group, "aliases": aliases}})
    return _notice(request, "/admin/categories", f"Zapisano kategorię „{category.name}”.")


@router.post("/categories/{category_id}/active")
def set_category_active(request: Request, category_id: int, db: Session = Depends(get_db),
                        _admin: User = categories_admin, active: int = Form(0)):
    category = _get_category(db, category_id)
    try:
        categories.set_active(db, category, bool(active))
    except categories.CategoryError as exc:
        db.rollback()
        return _categories_page(request, db, status_code=exc.status_code, error=str(exc))
    return _notice(request, "/admin/categories", f"Kategoria „{category.name}” jest teraz "
                                                           f"{'aktywna' if category.is_active else 'nieaktywna'}.")


@router.post("/categories/{category_id}/move")
def move_category(request: Request, category_id: int, db: Session = Depends(get_db),
                  _admin: User = categories_admin, direction: str = Form("")):
    category = _get_category(db, category_id)
    try:
        categories.move(db, category, direction)
    except categories.CategoryError as exc:
        db.rollback()
        return _categories_page(request, db, status_code=exc.status_code, error=str(exc))
    return _notice(request, "/admin/categories")


@router.post("/categories/{category_id}/delete")
def delete_category(request: Request, category_id: int, db: Session = Depends(get_db),
                    _admin: User = categories_admin):
    category = _get_category(db, category_id)
    name = category.name
    try:
        categories.delete(db, category)
    except categories.CategoryError as exc:
        db.rollback()
        return _categories_page(request, db, status_code=exc.status_code, error=str(exc))
    return _notice(request, "/admin/categories", f"Usunięto kategorię „{name}”.")


def _get_element(db: Session, element_id: int) -> SheetElement:
    element = db.get(SheetElement, element_id)
    if element is None:
        raise HTTPException(404, "Nie ma takiego elementu")
    return element


def _elements_page(request: Request, db: Session, *, status_code: int = 200, error: str | None = None,
                   new_name: str = "", edit_values: dict[int, str] | None = None):
    if request.headers.get("accept") == "application/json":
        used = sheet_elements.usage_counts(db)
        return _json({"items": [_dictionary_row(item, used) for item in sheet_elements.ordered(db)]},
                     status_code, error)
    return render_admin(request, db, "admin_sheet_elements.html", status_code=status_code, error=error,
                        elements=sheet_elements.ordered(db), used=sheet_elements.usage_counts(db),
                        new_name=new_name, edit_values=edit_values or {})


def _element_action(request: Request, db: Session, action, notice: str, **failed):
    try:
        action()
    except sheet_elements.SheetElementError as exc:
        db.rollback()
        return _elements_page(request, db, status_code=exc.status_code, error=str(exc), **failed)
    return _notice(request, "/admin/sheet-elements", notice)


@router.get("/sheet-elements")
def sheet_elements_page(request: Request, db: Session = Depends(get_db), _admin: User = sheet_elements_admin):
    return _elements_page(request, db)


@router.post("/sheet-elements")
def create_sheet_element(request: Request, db: Session = Depends(get_db), _admin: User = sheet_elements_admin,
                         name: str = Form("")):
    return _element_action(request, db, lambda: sheet_elements.create(db, name),
                           "Dodano element arkusza.", new_name=name)


@router.post("/sheet-elements/{element_id}/update")
def update_sheet_element(request: Request, element_id: int, db: Session = Depends(get_db),
                         _admin: User = sheet_elements_admin, name: str = Form("")):
    element = _get_element(db, element_id)
    return _element_action(request, db, lambda: sheet_elements.rename(db, element, name),
                           "Zapisano nazwę elementu (istniejące arkusze zostają bez zmian).",
                           edit_values={element_id: name})


@router.post("/sheet-elements/{element_id}/active")
def set_sheet_element_active(request: Request, element_id: int, db: Session = Depends(get_db),
                             _admin: User = sheet_elements_admin, active: int = Form(0)):
    element = _get_element(db, element_id)
    return _element_action(request, db, lambda: sheet_elements.set_active(db, element, bool(active)),
                           f"Element „{element.name}” jest teraz {'aktywny' if active else 'nieaktywny'}.")


@router.post("/sheet-elements/{element_id}/move")
def move_sheet_element(request: Request, element_id: int, db: Session = Depends(get_db),
                       _admin: User = sheet_elements_admin, direction: str = Form("")):
    element = _get_element(db, element_id)
    return _element_action(request, db, lambda: sheet_elements.move(db, element, direction), "")


@router.post("/sheet-elements/{element_id}/delete")
def delete_sheet_element(request: Request, element_id: int, db: Session = Depends(get_db),
                         _admin: User = sheet_elements_admin):
    element = _get_element(db, element_id)
    name = element.name
    return _element_action(request, db, lambda: sheet_elements.delete(db, element),
                           f"Usunięto element „{name}”.")


def _get_league(db: Session, league_id: int) -> League:
    league = db.get(League, league_id)
    if league is None:
        raise HTTPException(404, "Nie ma takiej ligi")
    return league


def _leagues_page(request: Request, db: Session, *, status_code: int = 200, error: str | None = None,
                  new_name: str = "", edit_values: dict[int, str] | None = None):
    if request.headers.get("accept") == "application/json":
        used, clips = leagues.usage_counts(db), leagues.usage_counts(db, standalone=True)
        return _json({"items": [{**_dictionary_row(item, {}), "used": used.get(item.name, 0),
                                 "clips": clips.get(item.name, 0)} for item in leagues.ordered(db)]},
                     status_code, error)
    return render_admin(request, db, "admin_leagues.html", status_code=status_code, error=error,
                        items=leagues.ordered(db), used=leagues.usage_counts(db),
                        clips_used=leagues.usage_counts(db, standalone=True),
                        new_name=new_name, edit_values=edit_values or {})


def _league_action(request: Request, db: Session, action, notice: str | None = None, **failed):
    try:
        result = action()
    except leagues.LeagueError as exc:
        db.rollback()
        return _leagues_page(request, db, status_code=exc.status_code, error=str(exc), **failed)
    return _notice(request, "/admin/leagues", notice(result) if callable(notice) else notice or "")


@router.get("/leagues")
def leagues_page(request: Request, db: Session = Depends(get_db), _admin: User = leagues_admin):
    return _leagues_page(request, db)


@router.post("/leagues")
def create_league(request: Request, db: Session = Depends(get_db), _admin: User = leagues_admin,
                  name: str = Form("")):
    return _league_action(request, db, lambda: leagues.create(db, name),
                          lambda league: f"Dodano ligę „{league.name}”.", new_name=name)


def _renamed_notice(result: leagues.Renamed) -> str:
    if result.merged:
        return f"Połączono z ligą „{result.league.name}” — przeniesiono mecze: {result.moved_matches}."
    return f"Zapisano ligę „{result.league.name}” (zmieniono mecze: {result.moved_matches})."


@router.post("/leagues/{league_id}/update")
def update_league(request: Request, league_id: int, db: Session = Depends(get_db), _admin: User = leagues_admin,
                  name: str = Form(""), merge: int = Form(0)):
    league = _get_league(db, league_id)
    return _league_action(request, db, lambda: leagues.rename(db, league, name, merge=bool(merge)),
                          _renamed_notice, edit_values={league_id: name})


@router.post("/leagues/{league_id}/active")
def set_league_active(request: Request, league_id: int, db: Session = Depends(get_db),
                      _admin: User = leagues_admin, active: int = Form(0)):
    league = _get_league(db, league_id)
    return _league_action(request, db, lambda: leagues.set_active(db, league, bool(active)),
                          f"Liga „{league.name}” jest teraz {'aktywna' if active else 'nieaktywna'}.")


@router.post("/leagues/{league_id}/move")
def move_league(request: Request, league_id: int, db: Session = Depends(get_db), _admin: User = leagues_admin,
                direction: str = Form("")):
    league = _get_league(db, league_id)
    return _league_action(request, db, lambda: leagues.move(db, league, direction))


@router.post("/leagues/{league_id}/delete")
def delete_league(request: Request, league_id: int, db: Session = Depends(get_db), _admin: User = leagues_admin):
    league = _get_league(db, league_id)
    name = league.name
    return _league_action(request, db, lambda: leagues.delete(db, league), f"Usunięto ligę „{name}”.")


def _get_tag(db: Session, tag_id: int) -> Tag:
    tag = db.get(Tag, tag_id)
    if tag is None:
        raise HTTPException(404, "Nie ma takiego tagu")
    return tag


def _tags_page(request: Request, db: Session, *, status_code: int = 200, error: str | None = None,
               new_values: dict | None = None, edit_values: dict[int, dict] | None = None):
    if request.headers.get("accept") == "application/json":
        used = tags.usage_counts(db)
        return _json({
            "items": [{"id": tag.id, "code": tag.code, "name": tag.name, "description": tag.description,
                       "used": used.get(tag.id, 0)} for tag in tags.ordered(db)],
            "limits": {"code": tags.CODE_MAX, "name": tags.NAME_MAX, "description": tags.DESCRIPTION_MAX},
        }, status_code, error)
    return render_admin(request, db, "admin_tags.html", status_code=status_code, error=error,
                        items=tags.ordered(db), used=tags.usage_counts(db), code_max=tags.CODE_MAX,
                        name_max=tags.NAME_MAX, description_max=tags.DESCRIPTION_MAX,
                        new_values=new_values or {"code": "", "name": "", "description": ""},
                        edit_values=edit_values or {})


def _tag_action(request: Request, db: Session, action, notice: str | None = None, **failed):
    try:
        result = action()
    except tags.TagError as exc:
        db.rollback()
        return _tags_page(request, db, status_code=exc.status_code, error=str(exc), **failed)
    return _notice(request, "/admin/tags", notice(result) if callable(notice) else notice or "")


@router.get("/tags")
def tags_page(request: Request, db: Session = Depends(get_db), _admin: User = tags_admin):
    return _tags_page(request, db)


@router.post("/tags")
def create_tag(request: Request, db: Session = Depends(get_db), _admin: User = tags_admin,
               code: str = Form(""), name: str = Form(""), description: str = Form("")):
    return _tag_action(request, db, lambda: tags.create(db, code, name, description),
                       lambda tag: f"Dodano tag {tag.code} — {tag.name}.",
                       new_values={"code": code, "name": name, "description": description})


@router.post("/tags/{tag_id}/update")
def update_tag(request: Request, tag_id: int, db: Session = Depends(get_db), _admin: User = tags_admin,
               code: str = Form(""), name: str = Form(""), description: str = Form("")):
    tag = _get_tag(db, tag_id)
    return _tag_action(request, db, lambda: tags.update(db, tag, code, name, description),
                       lambda tag: f"Zapisano tag {tag.code}.",
                       edit_values={tag_id: {"code": code, "name": name, "description": description}})


@router.post("/tags/{tag_id}/move")
def move_tag(request: Request, tag_id: int, db: Session = Depends(get_db), _admin: User = tags_admin,
             direction: str = Form("")):
    tag = _get_tag(db, tag_id)
    return _tag_action(request, db, lambda: tags.move(db, tag, direction))


@router.post("/tags/{tag_id}/delete")
def delete_tag(request: Request, tag_id: int, db: Session = Depends(get_db), _admin: User = tags_admin):
    tag = _get_tag(db, tag_id)
    code = tag.code
    return _tag_action(request, db, lambda: tags.delete(db, tag),
                       lambda removed: f"Usunięto tag {code}" + (f" (zdjęty z klipów: {removed})." if removed else "."))


def _retention_page(request: Request, db: Session, *, status_code: int = 200, error: str | None = None,
                    notice: str | None = None, days_value: str | None = None):
    last_run, last_summary = retention.last_run(db)
    rows, pager = disk.video_rows(db, parse_page(request.query_params.get("page")))
    if request.headers.get("accept") == "application/json":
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
        }, status_code, error)
    return render_admin(
        request, db, "admin_retention.html", status_code=status_code, error=error, notice=notice,
        days=services.retention_days(db), days_value=days_value, days_min=config.RETENTION_DAYS_MIN,
        days_max=config.RETENTION_DAYS_MAX, usage=disk.usage(db), idle_minutes=config.UPLOAD_IDLE_MINUTES, rows=rows, pager=pager,
        rejections=disk.recent_rejections(db),
        last_run=last_run, last_summary=last_summary)


@router.get("/retention")
def retention_page(request: Request, db: Session = Depends(get_db), _admin: User = retention_admin):
    return _retention_page(request, db)


@router.post("/retention")
def save_retention(request: Request, db: Session = Depends(get_db), _admin: User = retention_admin,
                   days: str = Form(""), recalculate: int = Form(0)):
    try:
        value = retention.parse_retention_days(days)
    except retention.RetentionError as exc:
        return _retention_page(request, db, status_code=422, error=str(exc), days_value=days)
    change = retention.set_retention_days(db, value, bool(recalculate))
    notice = f"Zapisano: pełne nagranie jest przechowywane {value} dni od wgrania (dotyczy nowych nagrań)."
    if recalculate:
        notice = (f"Zapisano: {value} dni. Przeliczono termin {change.recalculated} istniejących nagrań"
                  + (f"; {change.overdue} jest już po nowym terminie i zostanie usunięte przy najbliższym "
                     "sprzątaniu (workera)." if change.overdue else "."))
    return _notice(request, "/admin/retention", notice)


@router.post("/videos/{video_id}/purge")
def purge_video(request: Request, video_id: int, db: Session = Depends(get_db), _admin: User = retention_admin):
    video = db.get(Video, video_id)
    if video is None:
        raise HTTPException(404, "Nie ma takiego nagrania")
    name = f"{video.match.title} — {video.display_name}"
    try:
        retention.purge_video(db, video)
    except retention.PurgeError as exc:
        db.rollback()
        return _retention_page(request, db, status_code=409, error=f"Nie usunięto nagrania „{name}”: {exc}")
    return _notice(request, "/admin/retention", f"Usunięto pełne nagranie „{name}”. Klipy zostają.")


@router.post("/retention/rejections/clear")
def clear_rejections(request: Request, db: Session = Depends(get_db), _admin: User = retention_admin):
    removed = uploads.clear_rejections(db)
    return _notice(request, "/admin/retention", f"Wyczyszczono listę odrzuconych uploadów ({removed}).")


@router.post("/retention/rejections/{rejection_id}/delete")
def delete_rejection(request: Request, rejection_id: int, db: Session = Depends(get_db),
                     _admin: User = retention_admin):
    if not uploads.delete_rejection(db, rejection_id):
        raise HTTPException(404, "Nie ma takiego wpisu")
    return _notice(request, "/admin/retention", "Usunięto wpis o odrzuconym uploadzie.")


def _job_json(row: activity.JobRow, now) -> dict:
    return {
        "id": row.job.id, "kind": row.kind, "name": row.name, "match_id": row.match_id, "match": row.match_title,
        "owner": row.owner, "state": row.job.status, "percent": row.percent, "since": local(row.since, "%H:%M"),
        "seconds": format_clock(row.seconds),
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
            "expires": local(u.expires_at, "%d.%m. %H:%M"),
        } for u in snap["upload_rows"]],
        "jobs": [_job_json(row, now) for row in (*snap["running_jobs"], *snap["waiting_jobs"])],
        "failures": [_job_json(row, now) for row in snap["failed_jobs"]],
    }


@router.get("/activity")
def activity_page(request: Request, db: Session = Depends(get_db), _admin: User = activity_admin):
    if request.headers.get("accept") == "application/json":
        return _json(_activity_json(db))
    return render_admin(request, db, "admin_activity.html", **activity.snapshot(db))


@router.get("/activity/panel")
def activity_panel(request: Request, db: Session = Depends(get_db), _admin: User = activity_admin):
    response = render(request, "_activity_panel.html", **activity.snapshot(db))
    response.headers["Cache-Control"] = "no-store"
    return response


@router.post("/activity/uploads/cancel")
def cancel_upload(request: Request, db: Session = Depends(get_db), _admin: User = activity_admin,
                  upload_id: str = Form("")):
    """`upload_id` is the page's opaque handle (`activity.handle`), never the tus id. A running PATCH of the
    same upload is not waited for: its next write finds the row gone and ends with 404.
    """
    up = activity.find_running_upload(db, upload_id)
    if up is None:
        return _notice(request, "/admin/activity", "To wgrywanie już się zakończyło albo zostało przerwane.")
    owner = db.get(User, up.user_id)
    audit.annotate(request, target=f"match {up.match_id}, user {up.user_id}" if up.match_id else f"user {up.user_id}")
    name = up.filename
    uploads.discard(db, up)
    return _notice(
        request, "/admin/activity", f"Przerwano wgrywanie pliku „{name}” ({owner.name if owner else 'konto usunięte'}). "
                                    "Zarezerwowane miejsce zostało zwolnione.")


@router.get("/audit")
def audit_page(request: Request, db: Session = Depends(get_db), _admin: User = audit_admin):
    filters = audit_log.parse_filters(request.query_params)
    rows, pager = audit_log.events(db, filters)
    if request.headers.get("accept") == "application/json":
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
    return render_admin(request, db, "admin_audit.html", rows=rows, pager=pager, f=filters,
                        users=audit_log.user_choices(db), actions=audit_log.action_choices(db),
                        periods={key: label for key, (label, _) in audit_log.PERIODS.items()},
                        page_href=filters.query, keep_days=config.AUDIT_KEEP_DAYS,
                        describe_target=audit.describe_target)
