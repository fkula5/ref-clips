from __future__ import annotations

from fastapi import APIRouter, BackgroundTasks, Depends, Form, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from sqlalchemy.orm import Session

from app import accounts, audit, auth, config, password_reset
from app.db import get_db
from app.models import INVITE_PURPOSES

public_router = APIRouter()
router = APIRouter()

THROTTLE_MESSAGE = (f"Zbyt wiele nieudanych prób logowania. Spróbuj ponownie za "
                    f"{config.LOGIN_WINDOW_MINUTES} minut.")


RESET_THROTTLE_MESSAGE = (f"Zbyt wiele próśb o reset hasła. Spróbuj ponownie za "
                          f"{config.RESET_IP_WINDOW_MINUTES} minut.")
TOKEN_THROTTLE_MESSAGE = (f"Zbyt wiele prób z nieprawidłowymi linkami. Spróbuj ponownie za "
                          f"{config.TOKEN_MISS_WINDOW_MINUTES} minut.")


@public_router.post("/forgot-password")
def forgot_password(request: Request, background: BackgroundTasks, db: Session = Depends(get_db),
                    email: str = Form(""), contact_url: str = Form("")):
    """Whatever happens to the request (no such account, inactive, limits, honeypot) the answer is the same;
    only a malformed address and the per-IP limit are told apart, and neither depends on accounts.
    """
    neutral = JSONResponse({"sent": True, "minutes": config.PASSWORD_RESET_MINUTES},
                           headers={"Cache-Control": "no-store"})
    if contact_url.strip():  # the honeypot: a human never sees this field
        return neutral
    address = accounts.normalize_email(email)
    if not accounts.valid_email(address):
        return JSONResponse({"detail": "Podaj poprawny adres e-mail."}, status_code=422)
    audit.annotate(request, target=f"email {address[:200]}")
    try:
        pending = password_reset.request_reset(db, address, auth.client_ip(request))
    except password_reset.ResetThrottled:
        return JSONResponse({"detail": RESET_THROTTLE_MESSAGE}, status_code=429,
                            headers={"Retry-After": str(config.RESET_IP_WINDOW_MINUTES * 60)})
    if pending is not None:
        background.add_task(password_reset.deliver, pending)
    return neutral


@router.post("/logout")
def logout(request: Request, db: Session = Depends(get_db)):
    accounts.end_session(db, request.cookies.get(config.SESSION_COOKIE))
    response = RedirectResponse("/login", status_code=303)
    auth.clear_session_cookie(response)
    return response


def _token_page(**context):
    """A response for a token in the URL: it must not leak via Referer and must not be cached."""
    invite = context.get("invite")
    status = context.get("status_code", 200)
    payload = ({"email": invite.user.email, "name": invite.user.name, "purpose": context.get("purpose", "")}
               if invite is not None and status == 200 else {
                   "detail": context.get("error") or context.get("throttle_message") or "Link jest nieprawidłowy lub wygasł.",
               })
    response = JSONResponse(payload, status_code=status)
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Cache-Control"] = "no-store"
    return response


def _usable_invite(request: Request, db: Session, token: str):
    """The invite, or the page to answer with. Unusable links are counted per IP (the tokens are 256-bit,
    so this only caps the noise); a throttled address is refused before the token is even looked at.
    """
    ip = auth.client_ip(request)
    if password_reset.token_throttled(db, ip):
        response = _token_page(status_code=429, invite=None, error=None, throttled=True,
                               throttle_message=TOKEN_THROTTLE_MESSAGE)
        response.headers["Retry-After"] = str(config.TOKEN_MISS_WINDOW_MINUTES * 60)
        return response
    invite = accounts.find_invite(db, token)
    if invite is None:
        password_reset.note_token_miss(db, ip)
        return _token_page(status_code=410, invite=None, error=None)
    return invite


@public_router.get("/set-password/{token}")
def set_password_page(request: Request, token: str, db: Session = Depends(get_db)):
    invite = _usable_invite(request, db, token)
    if isinstance(invite, Response):
        return invite
    return _token_page(invite=invite, error=None, purpose=INVITE_PURPOSES[invite.purpose])


@public_router.post("/set-password/{token}")
def set_password(request: Request, token: str, db: Session = Depends(get_db),
                 password: str = Form(""), password2: str = Form("")):
    invite = _usable_invite(request, db, token)
    if isinstance(invite, Response):
        return invite
    error = None
    if password != password2:
        error = "Hasła nie są takie same."
    else:
        try:
            accounts.redeem_invite(db, invite, password)
        except accounts.AccountError as exc:
            error = str(exc)
    if error:
        return _token_page(status_code=422, invite=invite, error=error,
                           purpose=INVITE_PURPOSES[invite.purpose])
    audit.annotate(request, user_id=invite.user_id)
    return Response(status_code=204, headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})
