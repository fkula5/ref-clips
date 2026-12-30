"""Invite links to a workspace (WS-03, WS-04): the links, joining with a signed-in account, registration with an
e-mail confirmation and the decision about a request. Who may manage links and requests is decided in
`app/permissions.py`.

This is the only way an account appears without an administrator, so:
- joining only ever creates a pending membership, which gives no access (app/workspaces.py);
- no account exists until the address has been confirmed, and asking for one is answered identically whether or
  not the address has an account: the difference is only in the mail, sent after the response;
- tokens are stored as hashes, and every public action is counted in the database (config.JOIN_*).
"""
from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import accounts, config, digest, mail, notify, security
from app.models import (LoginAttempt, PasswordResetRequest, User, Workspace, WorkspaceInvite, WorkspaceMember,
                        WorkspaceMemberRole, WorkspaceRegistration)
from app.password_reset import compose, count_requests, email_key, mask_email, prune_requests
from app.timeutil import utcnow

log = logging.getLogger("invites")

_lock = threading.Lock()

THROTTLE_MESSAGE = f"Zbyt wiele prób. Spróbuj ponownie za {config.JOIN_IP_WINDOW_MINUTES} minut."
LINK_THROTTLE_MESSAGE = "Z tego linku wysłano ostatnio zbyt wiele próśb. Spróbuj ponownie później."
GLOBAL_THROTTLE_MESSAGE = "Aplikacja wysłała ostatnio zbyt wiele takich wiadomości. Spróbuj ponownie później."


class Throttled(Exception):
    """None of the limits that raise this depends on whether an address has an account."""


class LinkGone(Exception):
    """The invite link or the confirmation link stopped working between the check and the write."""


class AccountExists(Exception):
    pass


class JoinError(ValueError):
    pass


@dataclass
class PendingMail:
    sender: mail.Sender
    email: str
    name: str
    subject: str
    template: str
    context: dict


def _live(now: datetime):
    return WorkspaceInvite.revoked_at.is_(None) & (WorkspaceInvite.expires_at > now)


def _is_live(db: Session, invite_id: int) -> bool:
    return db.scalar(select(WorkspaceInvite.id).where(WorkspaceInvite.id == invite_id, _live(utcnow()))) is not None


# ---------------------------------------------------------------------------------------------------------------
# Links


def create_link(db: Session, workspace: Workspace, creator: User) -> tuple[WorkspaceInvite, str]:
    token = security.new_token()
    invite = WorkspaceInvite(workspace_id=workspace.id, token_hash=security.hash_token(token),
                             created_by=creator.id, expires_at=utcnow() + timedelta(days=config.WORKSPACE_INVITE_DAYS))
    db.add(invite)
    db.commit()
    return invite, token


def live_links(db: Session, workspace: Workspace) -> list[WorkspaceInvite]:
    return list(db.scalars(select(WorkspaceInvite).where(WorkspaceInvite.workspace_id == workspace.id, _live(utcnow()))
                           .order_by(WorkspaceInvite.id.desc())))


def revoke(db: Session, workspace: Workspace, invite_id: int) -> bool:
    """Unfinished registrations of the link are dropped with it; requests already pending stay."""
    invite = db.get(WorkspaceInvite, invite_id)
    if invite is None or invite.workspace_id != workspace.id:
        return False
    if invite.revoked_at is None:
        invite.revoked_at = utcnow()
    db.execute(delete(WorkspaceRegistration).where(WorkspaceRegistration.invite_id == invite.id))
    db.commit()
    return True


def find_link(db: Session, token: str) -> WorkspaceInvite | None:
    return db.scalar(select(WorkspaceInvite).where(
        WorkspaceInvite.token_hash == security.hash_token(token), _live(utcnow())))


def find_registration(db: Session, token: str) -> WorkspaceRegistration | None:
    return db.scalar(select(WorkspaceRegistration).join(WorkspaceInvite).where(
        WorkspaceRegistration.token_hash == security.hash_token(token),
        WorkspaceRegistration.expires_at > utcnow(), _live(utcnow())))


# ---------------------------------------------------------------------------------------------------------------
# Limits


def _since(now: datetime, **ago) -> object:
    return PasswordResetRequest.requested_at >= now - timedelta(**ago)


def _check_ip(db: Session, kind: str, ip: str, now: datetime, limit: int) -> None:
    if count_requests(db, PasswordResetRequest.kind == kind, PasswordResetRequest.ip == ip,
                      _since(now, minutes=config.JOIN_IP_WINDOW_MINUTES)) >= limit:
        db.commit()  # keeps the pruning only
        raise Throttled(THROTTLE_MESSAGE)


def _record(db: Session, kind: str, ip: str, now: datetime, **values) -> None:
    db.add(PasswordResetRequest(kind=kind, ip=ip, requested_at=now, **values))


def count_action(db: Session, kind: str, ip: str, limit: int) -> None:
    """The per-client limit of a public page or form; raises Throttled."""
    now = utcnow()
    with _lock:
        prune_requests(db, now)
        _check_ip(db, kind, ip, now, limit)
        _record(db, kind, ip, now)
        db.commit()


# ---------------------------------------------------------------------------------------------------------------
# Registration


def request_registration(db: Session, invite: WorkspaceInvite, email: str, ip: str) -> PendingMail | None:
    """`email` is normalised and valid. Returns the mail to send: the confirmation link for a new address, a hint
    to sign in for one that has an account, nothing for a deactivated account or an address over its own limit.
    The caller must answer the same in every case. The other limits count requests, not mails, so refusing them
    tells nothing about accounts.
    """
    now = utcnow()
    key = email_key(email)
    asked = PasswordResetRequest.kind == "join_mail"
    with _lock:
        prune_requests(db, now)
        _check_ip(db, "join_mail", ip, now, config.JOIN_IP_MAX_REQUESTS)
        for scope, hourly, daily, message in (
                (PasswordResetRequest.invite_id == invite.id, config.JOIN_MAIL_LINK_MAX_PER_HOUR,
                 config.JOIN_MAIL_LINK_MAX_PER_DAY, LINK_THROTTLE_MESSAGE),
                (asked, config.JOIN_MAIL_GLOBAL_PER_HOUR, config.JOIN_MAIL_GLOBAL_PER_DAY, GLOBAL_THROTTLE_MESSAGE)):
            if (count_requests(db, asked, scope, _since(now, hours=1)) >= hourly
                    or count_requests(db, asked, scope, _since(now, hours=24)) >= daily):
                db.commit()
                log.warning("Invite registration mails: a limit is reached (link %s)", invite.id)
                raise Throttled(message)
        mailed = (asked, PasswordResetRequest.mailed.is_(True), PasswordResetRequest.email_key == key)
        within = (count_requests(db, *mailed, _since(now, minutes=config.JOIN_MAIL_COOLDOWN_MINUTES)) == 0
                  and count_requests(db, *mailed, _since(now, hours=1)) < config.JOIN_MAIL_PER_ADDRESS_HOUR
                  and count_requests(db, *mailed, _since(now, hours=24)) < config.JOIN_MAIL_PER_ADDRESS_DAY)
        user = db.scalar(select(User).where(User.email == email))
        sender, base = mail.get_sender(), digest.base_url()
        allowed = within and sender is not None and bool(base) and (user is None or user.is_active)
        _record(db, "join_mail", ip, now, email_key=key, mailed=allowed, invite_id=invite.id)
        pending = None
        if allowed:
            context = {"workspace": invite.workspace.name}
            if user is None:
                token = security.new_token()
                db.execute(delete(WorkspaceRegistration).where(
                    WorkspaceRegistration.invite_id == invite.id, WorkspaceRegistration.email == email))
                db.add(WorkspaceRegistration(invite_id=invite.id, email=email, token_hash=security.hash_token(token),
                                             expires_at=now + timedelta(hours=config.REGISTRATION_HOURS)))
                context |= {"link": f"{base}/register/{token}", "hours": config.REGISTRATION_HOURS}
                pending = PendingMail(sender, email, "", "ref-clips — potwierdź adres e-mail", "register", context)
            else:
                context["name"] = user.name
                pending = PendingMail(sender, email, user.name, "ref-clips — masz już konto", "account_exists",
                                      context)
        db.commit()
    return pending


def deliver(pending: PendingMail) -> None:
    """Background task. Logs the class of a failure only: SMTP errors quote the recipient."""
    try:
        pending.sender.send(compose(pending.name, pending.email, pending.subject, pending.template, pending.context))
    except Exception as exc:  # noqa: BLE001 - nobody is waiting for the result
        log.warning("Invite mail to %s failed: %s", mask_email(pending.email), type(exc).__name__)
    else:
        log.info("Invite mail sent to %s", mask_email(pending.email))


def _pending_membership(workspace_id: int) -> WorkspaceMember:
    return WorkspaceMember(workspace_id=workspace_id, status="pending",
                           role_rows=[WorkspaceMemberRole(role="referee")])


def clean_name(name: str) -> str:
    name = " ".join(name.split())
    if not name:
        raise accounts.AccountError("Podaj imię i nazwisko.")
    if len(name) > 100 or not name.isprintable():
        raise accounts.AccountError("Imię i nazwisko: najwyżej 100 zwykłych znaków.")
    return name


def complete_registration(db: Session, registration: WorkspaceRegistration, name: str, password: str) -> User:
    """Creates the account with a pending membership. The link works once: the row is claimed by deleting it, in the
    transaction that creates the account, and only while the invite link still works.
    """
    name = clean_name(name)
    error = accounts.validate_password(password)
    if error:
        raise accounts.AccountError(error)
    password_hash = security.hash_password(password)  # slow on purpose, so before the write lock is taken
    email, invite = registration.email, registration.invite
    now = utcnow()
    claimed = db.execute(delete(WorkspaceRegistration).where(
        WorkspaceRegistration.id == registration.id, WorkspaceRegistration.expires_at > now,
        WorkspaceRegistration.invite_id.in_(select(WorkspaceInvite.id).where(_live(now))))
        .execution_options(synchronize_session=False)).rowcount
    if not claimed:
        db.rollback()
        raise LinkGone
    if db.scalar(select(User.id).where(User.email == email)) is not None:  # created since the mail was sent
        db.commit()
        raise AccountExists
    user = User(email=email, name=name, password_hash=password_hash)
    user.member_rows.append(_pending_membership(invite.workspace_id))
    db.add(user)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise AccountExists from None
    db.execute(delete(WorkspaceRegistration).where(WorkspaceRegistration.email == email)
               .execution_options(synchronize_session=False))
    db.execute(delete(LoginAttempt).where(LoginAttempt.email == email))
    notify.join_requested(db, invite.workspace, user)
    db.commit()
    return user


def prune_registrations(db: Session) -> int:
    removed = db.execute(delete(WorkspaceRegistration).where(WorkspaceRegistration.expires_at <= utcnow())).rowcount
    db.commit()
    return removed


# ---------------------------------------------------------------------------------------------------------------
# Joining and the decision


def join(db: Session, user: User, invite: WorkspaceInvite, ip: str) -> str:
    """Returns the status of the membership. An existing one, pending or active, is left exactly as it is."""
    member = user.membership(invite.workspace_id)
    if member is not None:
        return member.status
    now = utcnow()
    key = email_key(user.email)
    with _lock:
        prune_requests(db, now)
        _check_ip(db, "join", ip, now, config.JOIN_IP_MAX_REQUESTS)
        if count_requests(db, PasswordResetRequest.kind == "join", PasswordResetRequest.email_key == key,
                          _since(now, hours=1)) >= config.JOIN_PER_ACCOUNT_HOUR:
            db.commit()
            raise Throttled("Wysłano zbyt wiele próśb o dołączenie. Spróbuj ponownie za godzinę.")
        if count_requests(db, PasswordResetRequest.kind == "join", PasswordResetRequest.invite_id == invite.id,
                          _since(now, hours=24)) >= config.JOIN_MAIL_LINK_MAX_PER_DAY:
            db.commit()
            raise Throttled(LINK_THROTTLE_MESSAGE)
        _record(db, "join", ip, now, email_key=key, invite_id=invite.id)
        user.member_rows.append(_pending_membership(invite.workspace_id))
        try:
            db.flush()
        except IntegrityError:  # the same request sent twice at once
            db.rollback()
            return "pending"
        if not _is_live(db, invite.id):
            db.rollback()
            raise LinkGone
        notify.join_requested(db, invite.workspace, user)
        db.commit()
    return "pending"


def requests(db: Session, workspace: Workspace) -> list[tuple[User, datetime]]:
    rows = db.execute(select(User, WorkspaceMember.created_at).join(WorkspaceMember, WorkspaceMember.user_id == User.id)
                      .where(WorkspaceMember.workspace_id == workspace.id, WorkspaceMember.status == "pending")
                      .order_by(WorkspaceMember.created_at, User.id))
    return [(user, asked) for user, asked in rows]


def applicant(db: Session, workspace: Workspace, user_id: int) -> User | None:
    member = db.get(WorkspaceMember, (workspace.id, user_id))
    return db.get(User, user_id) if member is not None and member.status == "pending" else None


def _decided(db: Session, workspace: Workspace, user: User, changed: int) -> None:
    if not changed:  # somebody else was first
        db.rollback()
        raise JoinError("Ta prośba została już rozpatrzona.")
    notify.join_request_closed(db, workspace.id, user.id)
    db.commit()
    db.expire(user)


def _pending_row(workspace: Workspace, user: User):
    return ((WorkspaceMember.workspace_id == workspace.id) & (WorkspaceMember.user_id == user.id)
            & (WorkspaceMember.status == "pending"))


def approve(db: Session, workspace: Workspace, user: User) -> None:
    if not user.is_active:
        raise JoinError("To konto jest nieaktywne, więc nie może dołączyć. Prośbę można odrzucić.")
    changed = db.execute(update(WorkspaceMember).where(_pending_row(workspace, user)).values(status="active")).rowcount
    _decided(db, workspace, user, changed)


def reject(db: Session, workspace: Workspace, user: User) -> None:
    """The account stays; only its request for this workspace goes."""
    changed = db.execute(delete(WorkspaceMember).where(_pending_row(workspace, user))).rowcount
    _decided(db, workspace, user, changed)
