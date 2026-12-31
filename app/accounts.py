from __future__ import annotations

import re
from datetime import timedelta

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app import config, revocation, security, workspaces
from app.models import USER_ROLES, AuthSession, Invite, LoginAttempt, User
from app.timeutil import utcnow

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class AccountError(ValueError):
    pass


class InvalidCredentials(Exception):
    pass


class LoginThrottled(Exception):
    pass


def normalize_email(email: str) -> str:
    return email.strip().lower()


def valid_email(email: str) -> bool:
    """For an already normalised address."""
    return len(email) <= 255 and bool(_EMAIL_RE.match(email))


def validate_password(password: str) -> str | None:
    if len(password) < config.MIN_PASSWORD_LENGTH:
        return f"Hasło musi mieć co najmniej {config.MIN_PASSWORD_LENGTH} znaków."
    if len(password) > 256:
        return "Hasło jest zbyt długie (maks. 256 znaków)."
    return None


def is_throttled(db: Session, email: str, ip: str) -> bool:
    since = utcnow() - timedelta(minutes=config.LOGIN_WINDOW_MINUTES)
    for column, value in ((LoginAttempt.email, email), (LoginAttempt.ip, ip)):
        count = db.scalar(select(func.count()).select_from(LoginAttempt)
                          .where(column == value, LoginAttempt.attempted_at >= since))
        if count >= config.LOGIN_MAX_ATTEMPTS:
            return True
    return False


def authenticate(db: Session, email: str, password: str, ip: str) -> User:
    email = normalize_email(email)[:255]
    if is_throttled(db, email, ip):
        raise LoginThrottled
    user = db.scalar(select(User).where(User.email == email))
    if user is not None and user.password_hash and user.is_active:
        ok = security.verify_password(user.password_hash, password)
    else:
        security.verify_password(security.dummy_hash(), password)  # equalise response time
        ok = False
    if not ok:
        now = utcnow()
        db.execute(delete(LoginAttempt).where(
            LoginAttempt.attempted_at < now - timedelta(minutes=config.LOGIN_WINDOW_MINUTES)))
        db.add(LoginAttempt(email=email, ip=ip, attempted_at=now))
        db.commit()
        raise InvalidCredentials
    # success resets the account's counter, not the IP's
    db.execute(delete(LoginAttempt).where(LoginAttempt.email == email))
    db.commit()
    if security.needs_rehash(user.password_hash):
        user.password_hash = security.hash_password(password)
        db.commit()
    return user


def create_session(db: Session, user: User) -> str:
    now = utcnow()
    db.execute(delete(AuthSession).where(AuthSession.expires_at < now))
    token = security.new_token()
    db.add(AuthSession(user_id=user.id, token_hash=security.hash_token(token),
                       csrf_token=security.new_token(),
                       expires_at=now + timedelta(days=config.SESSION_DAYS)))
    db.commit()
    return token


def get_session(db: Session, token: str | None) -> AuthSession | None:
    if not token:
        return None
    session = db.scalar(select(AuthSession).where(
        AuthSession.token_hash == security.hash_token(token)))
    if session is None or session.expires_at <= utcnow() or not session.user.is_active:
        return None
    return session


def refresh_session(db: Session, session: AuthSession) -> bool:
    """Extends to a full 30 days at most once a day; True if extended."""
    now = utcnow()
    if session.expires_at - now > timedelta(days=config.SESSION_DAYS) - timedelta(days=1):
        return False
    session.expires_at = now + timedelta(days=config.SESSION_DAYS)
    db.commit()
    return True


def end_session(db: Session, token: str | None) -> None:
    if token:
        db.execute(delete(AuthSession).where(AuthSession.token_hash == security.hash_token(token)))
        db.commit()


def end_all_sessions(db: Session, user_id: int) -> None:
    db.execute(delete(AuthSession).where(AuthSession.user_id == user_id))


def create_invite(db: Session, user: User, purpose: str, created_by: User | None, *,
                  ttl: timedelta | None = None, commit: bool = True) -> str:
    """Invalidates the account's earlier unused links."""
    now = utcnow()
    for old in db.scalars(select(Invite).where(Invite.user_id == user.id, Invite.used_at.is_(None))):
        old.used_at = now
    token = security.new_token()
    db.add(Invite(user_id=user.id, token_hash=security.hash_token(token), purpose=purpose,
                  expires_at=now + (ttl or timedelta(days=config.INVITE_DAYS)),
                  created_by=created_by.id if created_by else None))
    if commit:
        db.commit()
    return token


def find_invite(db: Session, token: str) -> Invite | None:
    invite = db.scalar(select(Invite).where(Invite.token_hash == security.hash_token(token)))
    if (invite is None or invite.used_at is not None or invite.expires_at <= utcnow()
            or not invite.user.is_active):
        return None
    return invite


def redeem_invite(db: Session, invite: Invite, password: str) -> None:
    """Also revokes the account's existing sessions."""
    error = validate_password(password)
    if error:
        raise AccountError(error)
    user = invite.user
    user.password_hash = security.hash_password(password)
    invite.used_at = utcnow()
    end_all_sessions(db, user.id)
    # whoever the throttle locked out (maybe the user, maybe someone guessing) can now log in with the new password
    db.execute(delete(LoginAttempt).where(LoginAttempt.email == user.email))
    db.commit()


def _clean_roles(roles) -> set[str]:
    wanted = set(roles)
    if not wanted:
        raise AccountError("Wybierz co najmniej jedną rolę.")
    if not wanted <= set(USER_ROLES):
        raise AccountError("Nieznana rola.")
    return wanted


def _active_admins_except(db: Session, user_id: int) -> int:
    admins = db.scalars(select(User).where(User.is_active.is_(True), User.id != user_id)).all()
    return sum(1 for u in admins if u.is_admin)


NO_LIVE_WORKSPACE = ("Wszystkie organizacje są zarchiwizowane, więc można nadać tylko rolę administratora. "
                     "Utwórz nową organizację albo przywróć zarchiwizowaną.")


def create_user(db: Session, *, email: str, name: str, roles, workspace_id: int | None,
                password: str | None = None) -> User:
    """The account becomes a member of `workspace_id`, which is where its coach and referee roles apply. None
    (every workspace is archived) is only for an administrator, who needs no membership.
    """
    email, name = normalize_email(email), " ".join(name.split())
    if not valid_email(email):
        raise AccountError("Podaj poprawny adres e-mail.")
    if not name:
        raise AccountError("Podaj imię i nazwisko.")
    if db.scalar(select(User.id).where(User.email == email)) is not None:
        raise AccountError("Konto z tym adresem e-mail już istnieje.")
    wanted = _clean_roles(roles)
    if workspace_id is None and wanted != {"admin"}:
        raise AccountError(NO_LIVE_WORKSPACE)
    user = User(email=email, name=name[:100])
    user.set_admin("admin" in wanted)
    if workspace_id is not None:
        user.set_member_roles(workspace_id, wanted)
    if password is not None:
        user.password_hash = security.hash_password(password)
    db.add(user)
    db.commit()
    return user


def update_roles(db: Session, user: User, roles, *, workspace_id: int | None) -> None:
    """Admin is global; coach and referee are saved in the given workspace. A role change never adds an existing
    account to a workspace.
    """
    wanted = _clean_roles(roles)
    if user.is_admin and "admin" not in wanted and user.is_active \
            and _active_admins_except(db, user.id) == 0:
        raise AccountError("Musi zostać co najmniej jeden aktywny administrator.")
    member = user.membership(workspace_id)
    if member is not None and member.status == "active":
        user.set_member_roles(workspace_id, wanted)
    elif wanted - {"admin"}:
        if workspace_id is None:
            raise AccountError(NO_LIVE_WORKSPACE)
        raise AccountError("To konto nie należy do tej organizacji, więc nie można nadać mu w niej roli "
                           "szkoleniowca ani sędziego.")
    user.set_admin("admin" in wanted)
    revocation.invite_links(db, user)
    db.commit()


def set_active(db: Session, user: User, active: bool) -> None:
    if not active and user.is_admin and user.is_active \
            and _active_admins_except(db, user.id) == 0:
        raise AccountError("Musi zostać co najmniej jeden aktywny administrator.")
    user.is_active = active
    if not active:
        end_all_sessions(db, user.id)
        revocation.invite_links(db, user)
    db.commit()


def ensure_admin(db: Session, *, email: str, name: str, password: str) -> tuple[User, bool]:
    error = validate_password(password)
    if error:
        raise AccountError(error)
    email = normalize_email(email)
    user = db.scalar(select(User).where(User.email == email))
    if user is None:
        return create_user(db, email=email, name=name, roles=["admin"], password=password,
                           workspace_id=workspaces.default_live(db)), True
    user.set_admin(True)
    user.password_hash = security.hash_password(password)
    user.is_active = True
    db.commit()
    return user, False
