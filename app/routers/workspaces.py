"""The members of one workspace. An account outside it is answered with 404, a member who may not manage it
with 403. The workspaces themselves are listed and created in `routers/admin.py`.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import audit, config, invites, members, permissions, sharing, workspaces
from app.auth import current_user, require
from app.db import get_db
from app.models import User, Workspace, WorkspaceMember
from app.timeutil import local
from app.web import mark_seen

router = APIRouter(prefix="/workspaces")

NOT_FOUND = "Nie ma takiej organizacji"
NO_MEMBER = "Nie ma takiej osoby w organizacji"
NO_REQUEST = "Nie ma takiej prośby o dołączenie"


def get_workspace(workspace_id: int, db: Session = Depends(get_db),
                  user: User = Depends(current_user)) -> Workspace:
    workspace = db.get(Workspace, workspace_id)
    if workspace is None or not workspaces.is_member(db, user, workspace.id):
        raise HTTPException(404, NOT_FOUND)
    return workspace


def managed(db: Session = Depends(get_db), workspace: Workspace = Depends(get_workspace),
            user: User = require(permissions.can_view_members, get_workspace)) -> Workspace:
    return workspace


def administered(workspace: Workspace = Depends(get_workspace), user: User = Depends(current_user)) -> Workspace:
    if not permissions.can_manage_workspaces(user):
        raise HTTPException(403, "Brak uprawnień do tej operacji")
    return workspace


def get_member(user_id: int, db: Session = Depends(get_db), workspace: Workspace = Depends(managed)) -> User:
    member = members.active_member(db, workspace, user_id)
    if member is None:
        raise HTTPException(404, NO_MEMBER)
    return member


def get_applicant(user_id: int, db: Session = Depends(get_db), workspace: Workspace = Depends(managed)) -> User:
    applicant = invites.applicant(db, workspace, user_id)
    if applicant is None:
        raise HTTPException(404, NO_REQUEST)
    return applicant


def _result(notice: str) -> JSONResponse:
    return JSONResponse({"notice": notice}, headers={"Cache-Control": "no-store"})


def _attempt(db: Session, action):
    try:
        return action()
    except (members.MemberError, invites.JoinError) as exc:
        db.rollback()
        raise HTTPException(422, str(exc)) from exc


def _require(allowed: bool) -> None:
    if not allowed:
        raise HTTPException(403, "Brak uprawnień do tej operacji")


def _listed_as(workspace: Workspace, *statuses: str):
    return select(WorkspaceMember.user_id).where(
        WorkspaceMember.workspace_id == workspace.id, WorkspaceMember.status.in_(statuses))


def _account_options(db: Session, query) -> list[dict[str, str]]:
    return [{"value": str(account.id), "label": f"{account.name} ({account.email})"}
            for account in db.scalars(query.where(User.is_active.is_(True)).order_by(User.name, User.id))]


@router.get("/{workspace_id}")
def workspace_page(request: Request, db: Session = Depends(get_db), workspace: Workspace = Depends(managed),
                   user: User = Depends(current_user)):
    mark_seen(request, db, workspace_id=workspace.id)
    administrator = permissions.can_manage_workspaces(user)
    live = workspace.archived_at is None
    listed = members.members(db, workspace)
    coordinator = next((m for m in listed if m.id == workspace.coordinator_id), None)
    return JSONResponse({
        "id": workspace.id, "name": workspace.name,
        "archived": None if live else local(workspace.archived_at, "%d.%m.%Y"),
        "can_archive": administrator,
        "pending_work": members.pending_work(db, workspace) if administrator and live else None,
        "coordinator": {"id": coordinator.id, "name": coordinator.name} if coordinator else None,
        "items": [{
            "id": member.id, "name": member.name, "active": member.is_active,
            "email": member.email if administrator else None,
            "coordinator": member.id == workspace.coordinator_id,
            "coach": "coach" in member.membership(workspace.id).roles,
            "referee": "referee" in member.membership(workspace.id).roles,
            "can_change_coach": live and permissions.can_change_coach_role(user, workspace, member),
            "can_change_referee": live and permissions.can_change_referee_role(user, workspace, member),
            "can_remove": permissions.can_remove_member(user, workspace, member),
        } for member in listed],
        # The address is shown to whoever decides: a name typed at registration proves nothing about the person.
        "requests": [{"id": applicant.id, "name": applicant.name, "email": applicant.email,
                      "active": applicant.is_active, "date": local(asked)}
                     for applicant, asked in invites.requests(db, workspace)],
        "invites": [{"id": invite.id, "created": local(invite.created_at), "expires": local(invite.expires_at),
                     "creator": invite.creator.name if invite.creator else None}
                    for invite in invites.live_links(db, workspace)],
        "invite_days": config.WORKSPACE_INVITE_DAYS,
        **sharing.history_notice(),
        # Accounts outside the workspace are shown to administrators only.
        "accounts": {
            "coordinator": _account_options(db, select(User).where(
                User.id.not_in(_listed_as(workspace, "pending")))),
            "add": _account_options(db, select(User).where(
                User.id.not_in(_listed_as(workspace, "pending", "active")))),
        } if administrator and live else None,
    }, headers={"Cache-Control": "no-store"})


@router.post("/{workspace_id}/archive")
def archive_workspace(db: Session = Depends(get_db), workspace: Workspace = Depends(administered)):
    _attempt(db, lambda: members.archive(db, workspace))
    return _result(f"Zarchiwizowano organizację „{workspace.name}”.")


@router.post("/{workspace_id}/restore")
def restore_workspace(db: Session = Depends(get_db), workspace: Workspace = Depends(administered)):
    _attempt(db, lambda: members.restore(db, workspace))
    return _result(f"Przywrócono organizację „{workspace.name}”.")


@router.post("/{workspace_id}/self-assessment-form")
def set_self_assessment_form(db: Session = Depends(get_db), workspace: Workspace = Depends(administered),
                             active: int = Form(0)):
    workspace.self_assessment_form = bool(active)
    db.commit()
    state = "włączony" if active else "wyłączony"
    return _result(f"Arkusz samooceny w organizacji „{workspace.name}” jest {state}.")


@router.post("/{workspace_id}/coordinator")
def set_coordinator(request: Request, db: Session = Depends(get_db),
                    workspace: Workspace = Depends(administered), user_id: str = Form("")):
    account = _attempt(db, lambda: members.set_coordinator(db, workspace, user_id))
    audit.annotate(request, target=f"workspace {workspace.id}, user {account.id}")
    return _result(f"Koordynator: {account.name}.")


@router.post("/{workspace_id}/members")
def add_member(request: Request, db: Session = Depends(get_db),
               workspace: Workspace = Depends(administered), user_id: str = Form("")):
    account = _attempt(db, lambda: members.add(db, workspace, user_id))
    audit.annotate(request, target=f"workspace {workspace.id}, user {account.id}")
    return _result(f"Dodano do organizacji: {account.name}.")


@router.post("/{workspace_id}/members/{user_id}/coach")
def set_coach(db: Session = Depends(get_db), workspace: Workspace = Depends(managed),
              member: User = Depends(get_member), user: User = Depends(current_user), active: int = Form(0)):
    _require(permissions.can_change_coach_role(user, workspace, member))
    members.set_role(db, workspace, member, "coach", bool(active))
    return _result(f"{member.name}: " + ("nadano rolę szkoleniowca." if active else "odebrano rolę szkoleniowca."))


@router.post("/{workspace_id}/members/{user_id}/referee")
def set_referee(db: Session = Depends(get_db), workspace: Workspace = Depends(managed),
                member: User = Depends(get_member), user: User = Depends(current_user), active: int = Form(0)):
    _require(permissions.can_change_referee_role(user, workspace, member))
    members.set_role(db, workspace, member, "referee", bool(active))
    return _result(f"{member.name}: " + ("nadano rolę sędziego." if active else "odebrano rolę sędziego."))


@router.post("/{workspace_id}/members/{user_id}/remove")
def remove_member(db: Session = Depends(get_db), workspace: Workspace = Depends(managed),
                  member: User = Depends(get_member), user: User = Depends(current_user)):
    _require(permissions.can_remove_member(user, workspace, member))
    handed_over = members.remove(db, workspace, member, user)
    notice = f"Usunięto z organizacji: {member.name}."
    if handed_over:
        groups = ", ".join(f"„{name}”" for name in handed_over)
        notice += f" Grupy bez szkoleniowca przejął koordynator: {groups}."
    return _result(notice)


@router.post("/{workspace_id}/invites")
def create_invite(request: Request, db: Session = Depends(get_db), workspace: Workspace = Depends(managed),
                  user: User = Depends(current_user)):
    """The only time the link can be read: the database holds its hash."""
    invite, token = invites.create_link(db, workspace, user)
    audit.annotate(request, target=f"workspace {workspace.id}, invite {invite.id}")
    base = config.PUBLIC_URL or str(request.base_url).rstrip("/")
    return JSONResponse({"url": f"{base}/join/{token}", "expires": local(invite.expires_at)}, status_code=201,
                        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})


@router.post("/{workspace_id}/invites/{invite_id}/revoke")
def revoke_invite(invite_id: int, db: Session = Depends(get_db), workspace: Workspace = Depends(managed)):
    if not invites.revoke(db, workspace, invite_id):
        raise HTTPException(404, "Nie ma takiego linku")
    return _result("Link unieważniony. Prośby wysłane wcześniej czekają nadal na decyzję.")


@router.post("/{workspace_id}/requests/{user_id}/approve")
def approve_request(db: Session = Depends(get_db), workspace: Workspace = Depends(managed),
                    applicant: User = Depends(get_applicant)):
    _attempt(db, lambda: invites.approve(db, workspace, applicant))
    return _result(f"Przyjęto do organizacji: {applicant.name}.")


@router.post("/{workspace_id}/requests/{user_id}/reject")
def reject_request(db: Session = Depends(get_db), workspace: Workspace = Depends(managed),
                   applicant: User = Depends(get_applicant)):
    name = applicant.name
    _attempt(db, lambda: invites.reject(db, workspace, applicant))
    return _result(f"Odrzucono prośbę: {name}.")
