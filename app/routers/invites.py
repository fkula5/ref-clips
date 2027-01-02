"""The public side of invite links: `/join/<token>` (the link a coach hands out) and `/register/<token>` (the
e-mailed confirmation). Managing links and requests is in `routers/workspaces.py`.
"""
from __future__ import annotations

from fastapi import APIRouter, BackgroundTasks, Depends, Form, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy.orm import Session

from app import accounts, archive, audit, auth, config, digest, invites, mail, password_reset, sharing
from app.db import get_db
from app.models import User, WorkspaceInvite
from app.routers.auth import TOKEN_THROTTLE_MESSAGE

public_router = APIRouter()
router = APIRouter()

LINK_GONE = "Link z zaproszeniem jest nieprawidłowy, wygasł albo został unieważniony."
CONFIRM_GONE = "Link potwierdzający jest nieprawidłowy, wygasł albo został już użyty."
ACCOUNT_EXISTS = "Konto z tym adresem już istnieje. Zaloguj się i otwórz link z zaproszeniem."
ARCHIVED = "Ta organizacja jest zarchiwizowana i nie przyjmuje nowych osób."


def _answer(payload: dict, status_code: int = 200, headers: dict | None = None) -> JSONResponse:
    """A response for a token in the URL: it must not leak via Referer and must not be cached."""
    return JSONResponse(payload, status_code=status_code,
                        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer", **(headers or {})})


def _refuse(message: str, status_code: int, retry_minutes: int | None = None) -> JSONResponse:
    headers = {"Retry-After": str(retry_minutes * 60)} if retry_minutes else None
    return _answer({"detail": message}, status_code, headers)


def _usable(request: Request, db: Session, find, token: str, gone: str):
    """What the token opens, or the response to give. Unusable links are counted per address, like those of
    /set-password, and a throttled address is refused before the token is looked at.
    """
    ip = auth.client_ip(request)
    if password_reset.token_throttled(db, ip):
        return _refuse(TOKEN_THROTTLE_MESSAGE, 429, config.TOKEN_MISS_WINDOW_MINUTES)
    found = find(db, token)
    if found is None:
        password_reset.note_token_miss(db, ip)
        return _refuse(gone, 410)
    workspace_id = found.workspace_id if isinstance(found, WorkspaceInvite) else found.invite.workspace_id
    if archive.is_archived(db, workspace_id):
        return _refuse(ARCHIVED, 410)
    return found


def _limited(request: Request, db: Session, kind: str, limit: int) -> JSONResponse | None:
    try:
        invites.count_action(db, kind, auth.client_ip(request), limit)
    except invites.Throttled as exc:
        return _refuse(str(exc), 429, config.JOIN_IP_WINDOW_MINUTES)
    return None


@public_router.get("/join/{token}")
def join_page(request: Request, token: str, db: Session = Depends(get_db)):
    invite = _usable(request, db, invites.find_link, token, LINK_GONE)
    if isinstance(invite, Response):
        return invite
    if refusal := _limited(request, db, "join_view", config.JOIN_VIEW_IP_MAX):
        return refusal
    session = accounts.get_session(db, request.cookies.get(config.SESSION_COOKIE))
    member = session.user.membership(invite.workspace_id) if session else None
    return _answer({"workspace": invite.workspace.name, "membership": member.status if member else None,
                    **sharing.history_notice()})


@public_router.post("/join/{token}/email")
def request_account(request: Request, token: str, background: BackgroundTasks, db: Session = Depends(get_db),
                    email: str = Form(""), contact_url: str = Form("")):
    """Whether the address has an account, is deactivated or is over its own limit, the answer is the same."""
    invite = _usable(request, db, invites.find_link, token, LINK_GONE)
    if isinstance(invite, Response):
        return invite
    neutral = _answer({"sent": True, "hours": config.REGISTRATION_HOURS})
    if contact_url.strip():  # the honeypot: a human never sees this field
        return neutral
    address = accounts.normalize_email(email)
    if not accounts.valid_email(address) or not mail.is_address(address):
        return _refuse("Podaj poprawny adres e-mail.", 422)
    if mail.get_sender() is None or not digest.base_url():
        return _refuse("Zakładanie kont jest teraz niedostępne: serwer nie wysyła e-maili.", 503)
    audit.annotate(request, target=f"workspace {invite.workspace_id}, email {address[:200]}")
    try:
        pending = invites.request_registration(db, invite, address, auth.client_ip(request))
    except invites.Throttled as exc:
        return _refuse(str(exc), 429, config.JOIN_IP_WINDOW_MINUTES)
    if pending is not None:
        background.add_task(invites.deliver, pending)
    return neutral


@public_router.get("/register/{token}")
def register_page(request: Request, token: str, db: Session = Depends(get_db)):
    registration = _usable(request, db, invites.find_registration, token, CONFIRM_GONE)
    if isinstance(registration, Response):
        return registration
    if refusal := _limited(request, db, "join_view", config.JOIN_VIEW_IP_MAX):
        return refusal
    return _answer({"email": registration.email, "workspace": registration.invite.workspace.name,
                    **sharing.history_notice()})


@public_router.post("/register/{token}")
def register(request: Request, token: str, db: Session = Depends(get_db), name: str = Form(""),
             password: str = Form(""), password2: str = Form("")):
    registration = _usable(request, db, invites.find_registration, token, CONFIRM_GONE)
    if isinstance(registration, Response):
        return registration
    if refusal := _limited(request, db, "register", config.JOIN_IP_MAX_REQUESTS):
        return refusal
    if password != password2:
        return _refuse("Hasła nie są takie same.", 422)
    workspace_id = registration.invite.workspace_id
    try:
        user = invites.complete_registration(db, registration, name, password)
    except accounts.AccountError as exc:
        return _refuse(str(exc), 422)
    except invites.AccountExists:
        return _refuse(ACCOUNT_EXISTS, 409)
    except invites.LinkGone:
        return _refuse(CONFIRM_GONE, 410)
    audit.annotate(request, user_id=user.id, target=f"workspace {workspace_id}")
    return Response(status_code=204, headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})


@router.post("/join/{token}")
def join(request: Request, token: str, db: Session = Depends(get_db), user: User = Depends(auth.current_user)):
    """A deactivated account has no session, so it cannot get here."""
    invite = _usable(request, db, invites.find_link, token, LINK_GONE)
    if isinstance(invite, Response):
        return invite
    workspace_id, name = invite.workspace_id, invite.workspace.name
    audit.annotate(request, target=f"workspace {workspace_id}, user {user.id}")
    try:
        membership = invites.join(db, user, invite, auth.client_ip(request))
    except invites.Throttled as exc:
        return _refuse(str(exc), 429, config.JOIN_IP_WINDOW_MINUTES)
    except invites.LinkGone:
        raise HTTPException(410, LINK_GONE) from None
    return _answer({"workspace": name, "membership": membership})
