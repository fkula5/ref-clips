"""Value dictionaries (roles, functions, statuses) are plain strings; consistency is enforced by CHECK
constraints.
"""
from __future__ import annotations

import datetime as dt
from datetime import datetime

from sqlalchemy import (BigInteger, Boolean, CheckConstraint, Column, Date, DateTime, Float, ForeignKey,
                        ForeignKeyConstraint, Index, Integer, String, Table, Text, UniqueConstraint, event, false,
                        func)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base

USER_ROLES = {"admin": "administrator", "coach": "szkoleniowiec", "referee": "sędzia"}
OFFICIAL_FUNCTIONS = {"CC": "CC (pierwszy)", "U1": "U1 (drugi)", "U2": "U2 (trzeci)"}
INVITE_PURPOSES = {"activate": "aktywacja konta", "reset": "reset hasła"}
VIDEO_STATUSES = {
    "uploading": "wgrywanie",
    "queued": "w kolejce do konwersji",
    "processing": "konwersja",
    "ready": "gotowe",
    "error": "błąd",
}
CLIP_STATUSES = {"new": "nowy", "queued": "w kolejce do cięcia", "cut": "wycięty", "error": "błąd cięcia"}
RATING_VERDICTS = {"correct": "prawidłowa", "incorrect": "nieprawidłowa", "debatable": "dyskusyjna"}
PERIODS = ["Q1", "Q2", "Q3", "Q4", "OT1", "OT2", "OT3"]
SHEET_DIFFICULTIES = {"latwy": "łatwy", "normalny": "normalny", "trudny": "trudny"}
SHEET_STATUSES = {"draft": "szkic", "published": "opublikowany"}
SELF_ASSESSMENT_STATUSES = {"draft": "szkic", "submitted": "wysłana"}
NOTIFICATION_KINDS = {
    "rating": "nowa ocena klipu", "rating_changed": "zmieniona ocena klipu",
    "clip_comment": "komentarz do klipu", "match_comment": "komentarz do meczu",
    "sheet_published": "opublikowany arkusz oceny", "group_added": "dodano Cię do grupy",
    "self_assessment": "wysłana samoocena", "join_request": "prośba o dołączenie do organizacji",
}
GROUP_ROLES = {"coach": "szkoleniowiec", "referee": "sędzia"}
DEFAULT_WORKSPACE_ID = 1
DEFAULT_WORKSPACE_NAME = "PZK"
WORKSPACE_MEMBER_STATUSES = ("pending", "active")
WORKSPACE_ROLES = ("coach", "referee")  # admin stays global, in user_roles only
# Events of the daily e-mail digest, in display order (see app/digest.py).
DIGEST_EVENTS = {
    "new_clips_in_groups": "Nowe opisane klipy w meczach sędziów z moich grup",
    "new_match_in_groups": "Nowe mecze sędziów z moich grup",
    "comments_and_ratings": "Komentarze i oceny dotyczące mnie",
    "sheet_published": "Opublikowane arkusze oceny moich meczów",
    "group_added": "Dodanie mnie do grupy",
    "self_assessment_submitted": "Wysłane samooceny sędziów z moich grup",
}


def _in(column: str, values) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def _workspace_column() -> Mapped[int]:
    # The server default lets code that knows nothing about workspaces keep inserting.
    return mapped_column(ForeignKey("workspaces.id"), server_default=str(DEFAULT_WORKSPACE_ID))


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(255), unique=True)  # always lowercase
    name: Mapped[str] = mapped_column(String(100))
    password_hash: Mapped[str | None] = mapped_column(String(255))  # None until activation
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    role_rows: Mapped[list[UserRole]] = relationship(cascade="all, delete-orphan", lazy="selectin")
    member_rows: Mapped[list[WorkspaceMember]] = relationship(cascade="all, delete-orphan")
    coordinated: Mapped[list[Workspace]] = relationship(viewonly=True)

    # There is deliberately no `roles` attribute: coach and referee exist only in a workspace, so every check has to
    # say in which one.

    @property
    def is_admin(self) -> bool:
        return any(r.role == "admin" for r in self.role_rows)

    def set_admin(self, admin: bool) -> None:
        if not admin:
            self.role_rows = [r for r in self.role_rows if r.role != "admin"]
        elif not self.is_admin:
            self.role_rows.append(UserRole(role="admin"))

    def membership(self, workspace_id: int | None) -> WorkspaceMember | None:
        return next((m for m in self.member_rows if m.workspace_id == workspace_id), None)

    def roles_in(self, workspace_id: int | None) -> set[str]:
        """What the account may act as in the workspace: the global admin role, plus the coach and referee roles of
        an active membership there. The coordinator counts as a coach.
        """
        roles = {"admin"} if self.is_admin else set()
        member = self.membership(workspace_id)
        if member is not None and member.status == "active":
            roles |= member.roles
            if any(w.id == workspace_id for w in self.coordinated):
                roles.add("coach")
        return roles

    def roles_anywhere(self) -> set[str]:
        """Only for what spans workspaces, such as the e-mail digest; never to decide about one object."""
        return self.roles_in(None).union(*(self.roles_in(m.workspace_id) for m in self.member_rows))

    def set_member_roles(self, workspace_id: int, roles) -> None:
        """Replaces the coach and referee roles held in the workspace, making the account an active member first if
        it is not one. Other role names are ignored.
        """
        member = self.membership(workspace_id)
        if member is None:
            member = WorkspaceMember(workspace_id=workspace_id, status="active")
            self.member_rows.append(member)
        wanted = set(roles) & set(WORKSPACE_ROLES)
        added = sorted(wanted - member.roles)
        member.role_rows = [r for r in member.role_rows if r.role in wanted]
        member.role_rows.extend(WorkspaceMemberRole(role=r) for r in added)


class UserRole(Base):
    __tablename__ = "user_roles"
    __table_args__ = (CheckConstraint(_in("role", USER_ROLES), name="role_valid"),)

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    role: Mapped[str] = mapped_column(String(20), primary_key=True)


class Workspace(Base):
    __tablename__ = "workspaces"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100), unique=True)
    coordinator_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    archived_at: Mapped[datetime | None] = mapped_column(DateTime)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    # The sheet was written for one organization; the others have none unless an administrator turns it on.
    self_assessment_form: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())


class WorkspaceMember(Base):
    __tablename__ = "workspace_members"
    __table_args__ = (CheckConstraint(_in("status", WORKSPACE_MEMBER_STATUSES), name="status_valid"),)

    workspace_id: Mapped[int] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True, index=True)
    status: Mapped[str] = mapped_column(String(10))
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    role_rows: Mapped[list[WorkspaceMemberRole]] = relationship(cascade="all, delete-orphan", lazy="selectin")

    @property
    def roles(self) -> set[str]:
        return {r.role for r in self.role_rows}


class WorkspaceMemberRole(Base):
    __tablename__ = "workspace_member_roles"
    __table_args__ = (
        ForeignKeyConstraint(["workspace_id", "user_id"],
                             ["workspace_members.workspace_id", "workspace_members.user_id"], ondelete="CASCADE"),
        CheckConstraint(_in("role", WORKSPACE_ROLES), name="role_valid"),
    )

    workspace_id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(primary_key=True)
    role: Mapped[str] = mapped_column(String(20), primary_key=True)


class WorkspaceInvite(Base):
    """A link many people can join with. Only the hash of its token is stored."""
    __tablename__ = "workspace_invites"

    id: Mapped[int] = mapped_column(primary_key=True)
    workspace_id: Mapped[int] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(DateTime)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime)

    workspace: Mapped[Workspace] = relationship()
    creator: Mapped[User | None] = relationship()


class WorkspaceRegistration(Base):
    """An address waiting to be confirmed before an account is created for it. The row is deleted when it is used,
    replaced, revoked or has expired, so the address of somebody without an account is not kept.
    """
    __tablename__ = "workspace_registrations"

    id: Mapped[int] = mapped_column(primary_key=True)
    invite_id: Mapped[int] = mapped_column(ForeignKey("workspace_invites.id", ondelete="CASCADE"), index=True)
    email: Mapped[str] = mapped_column(String(255), index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(DateTime, index=True)

    invite: Mapped[WorkspaceInvite] = relationship()


# The migration inserts this row itself; this covers databases built with create_all.
@event.listens_for(Workspace.__table__, "after_create")
def _create_default_workspace(table, connection, **_kwargs) -> None:
    connection.execute(table.insert().values(id=DEFAULT_WORKSPACE_ID, name=DEFAULT_WORKSPACE_NAME))


class AuthSession(Base):
    """Only the hash of the cookie token is stored."""
    __tablename__ = "sessions"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    csrf_token: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(DateTime)
    workspace_id: Mapped[int | None] = mapped_column(ForeignKey("workspaces.id", ondelete="SET NULL"))

    user: Mapped[User] = relationship(lazy="joined")


class Invite(Base):
    __tablename__ = "invites"
    __table_args__ = (CheckConstraint(_in("purpose", INVITE_PURPOSES), name="purpose_valid"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    purpose: Mapped[str] = mapped_column(String(20))
    expires_at: Mapped[datetime] = mapped_column(DateTime)
    used_at: Mapped[datetime | None] = mapped_column(DateTime)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    user: Mapped[User] = relationship(foreign_keys=[user_id])


class LoginAttempt(Base):
    __tablename__ = "login_attempts"

    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(255), index=True)
    ip: Mapped[str] = mapped_column(String(64), index=True)
    attempted_at: Mapped[datetime] = mapped_column(DateTime, index=True)


class PasswordResetRequest(Base):
    """Throttling state of the public flows. `email_key` is a hash, never the address; `mailed` says whether a mail
    was queued. Kinds: "reset" (/forgot-password), "token_miss" (an unusable link with a token), and of invite links
    "join_view" (a page opened), "join_mail" (a registration mail asked for), "register" (the form that creates the
    account) and "join" (a signed-in account asking to join).
    """
    __tablename__ = "password_reset_requests"

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(16), default="reset")
    email_key: Mapped[str] = mapped_column(String(64), default="", index=True)
    ip: Mapped[str] = mapped_column(String(64), index=True)
    mailed: Mapped[bool] = mapped_column(Boolean, default=False)
    requested_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    invite_id: Mapped[int | None] = mapped_column(Integer)  # no foreign key: the counter outlives the link


class Match(Base):
    __tablename__ = "matches"

    id: Mapped[int] = mapped_column(primary_key=True)
    date: Mapped[dt.date] = mapped_column(Date)
    level: Mapped[str] = mapped_column(String(100), default="")
    team_a_name: Mapped[str] = mapped_column(String(100), default="")
    team_a_color: Mapped[str] = mapped_column(String(50), default="białe")
    team_b_name: Mapped[str] = mapped_column(String(100), default="")
    team_b_color: Mapped[str] = mapped_column(String(50), default="ciemne")
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    # A hidden "carrier" of one clip added without a match (see app/standalone.py): it holds the league, the
    # referee and the uploaded file so the clip keeps working like any other. Every match list must skip it.
    standalone: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    workspace_id: Mapped[int] = _workspace_column()

    creator: Mapped[User | None] = relationship(foreign_keys=[created_by])
    officials: Mapped[list[MatchOfficial]] = relationship(
        back_populates="match", cascade="all, delete-orphan", order_by="MatchOfficial.function")
    videos: Mapped[list[Video]] = relationship(
        back_populates="match", cascade="all, delete-orphan", order_by="Video.id")
    clips: Mapped[list[Clip]] = relationship(
        back_populates="match", cascade="all, delete-orphan")
    comments: Mapped[list[Comment]] = relationship(
        back_populates="match", cascade="all, delete-orphan", order_by="Comment.id")
    sheets: Mapped[list[Sheet]] = relationship(
        back_populates="match", cascade="all, delete-orphan", order_by="Sheet.id")
    scoresheets: Mapped[list[MatchScoresheet]] = relationship(
        back_populates="match", cascade="all, delete-orphan", order_by="MatchScoresheet.id")
    self_assessments: Mapped[list[SelfAssessment]] = relationship(
        back_populates="match", cascade="all, delete-orphan", order_by="SelfAssessment.id")

    @property
    def teams(self) -> str:
        if self.standalone:
            return "klip bez meczu"
        a = self.team_a_name or self.team_a_color or "A"
        b = self.team_b_name or self.team_b_color or "B"
        return f"{a} – {b}"

    def _title(self, date_text: str) -> str:
        return f"{date_text} · {self.teams}"

    @property
    def title(self) -> str:
        if self.standalone:
            return f"Klip bez meczu · {self.level}" if self.level else "Klip bez meczu"
        return self._title(self.date.strftime("%d.%m.%Y"))

    @property
    def export_title(self) -> str:
        """The title with the ISO date: the CSV export keeps its machine format."""
        return self.title if self.standalone else self._title(self.date.isoformat())

    def official(self, function: str) -> MatchOfficial | None:
        return next((o for o in self.officials if o.function == function), None)


class MatchScoresheet(Base):
    """One file of the match scoresheet ("Protokół"). `path` is a generated storage key; the user's
    file name is kept only as the display and download name. `content_type` is detected from the file's
    magic bytes, never taken from the client.
    """
    __tablename__ = "match_scoresheets"

    id: Mapped[int] = mapped_column(primary_key=True)
    match_id: Mapped[int] = mapped_column(ForeignKey("matches.id", ondelete="CASCADE"), index=True)
    path: Mapped[str] = mapped_column(String(500))  # relative to DATA_DIR
    original_filename: Mapped[str] = mapped_column(String(255))
    content_type: Mapped[str] = mapped_column(String(50))
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    uploaded_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    match: Mapped[Match] = relationship(back_populates="scoresheets")
    uploader: Mapped[User | None] = relationship(foreign_keys=[uploaded_by])


class MatchOfficial(Base):
    """Crew slot: an account (user_id) or a typed name (name)."""
    __tablename__ = "match_officials"
    __table_args__ = (
        UniqueConstraint("match_id", "function"),
        CheckConstraint(_in("function", OFFICIAL_FUNCTIONS), name="function_valid"),
        CheckConstraint(
            "(user_id IS NOT NULL AND name IS NULL) OR (user_id IS NULL AND name IS NOT NULL)",
            name="user_or_name"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    match_id: Mapped[int] = mapped_column(ForeignKey("matches.id", ondelete="CASCADE"))
    function: Mapped[str] = mapped_column(String(2))
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    name: Mapped[str | None] = mapped_column(String(100))

    match: Mapped[Match] = relationship(back_populates="officials")
    user: Mapped[User | None] = relationship()

    @property
    def display_name(self) -> str:
        return self.user.name if self.user else (self.name or "")

    @property
    def label(self) -> str:
        return f"{self.function} · {self.display_name}"


class Video(Base):
    __tablename__ = "videos"

    id: Mapped[int] = mapped_column(primary_key=True)
    match_id: Mapped[int] = mapped_column(ForeignKey("matches.id", ondelete="CASCADE"))
    label: Mapped[str] = mapped_column(String(100), default="")
    original_filename: Mapped[str] = mapped_column(String(255), default="")
    original_path: Mapped[str | None] = mapped_column(String(500))  # relative to DATA_DIR
    proxy_path: Mapped[str | None] = mapped_column(String(500))  # relative to DATA_DIR
    size_bytes: Mapped[int] = mapped_column(BigInteger, default=0)
    # Draft size, set after conversion (lazily backfilled for older rows) so the admin panel does not
    # stat files on every request.
    proxy_bytes: Mapped[int | None] = mapped_column(BigInteger)
    duration: Mapped[float | None] = mapped_column(Float)
    fps: Mapped[float | None] = mapped_column(Float)
    # File contents: "full" (whole match) or comma-separated quarters, e.g. "Q1,Q2".
    content: Mapped[str] = mapped_column(String(50), default="full")
    status: Mapped[str] = mapped_column(String(20), default="uploading")
    error: Mapped[str | None] = mapped_column(Text)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    expires_at: Mapped[datetime | None] = mapped_column(DateTime)
    purged_at: Mapped[datetime | None] = mapped_column(DateTime)

    match: Mapped[Match] = relationship(back_populates="videos")
    marks: Mapped[list[PeriodMark]] = relationship(
        back_populates="video", cascade="all, delete-orphan", order_by="PeriodMark.time_sec")
    clips: Mapped[list[Clip]] = relationship(
        back_populates="video", cascade="all, delete-orphan", order_by="Clip.time_sec")
    jobs: Mapped[list[Job]] = relationship(
        back_populates="video", cascade="all, delete-orphan", order_by="Job.id")
    share_links: Mapped[list[ShareLink]] = relationship(
        back_populates="video", cascade="all, delete-orphan", passive_deletes=True)

    @property
    def display_name(self) -> str:
        return self.label or self.original_filename or f"Nagranie {self.id}"

    @property
    def latest_job(self) -> Job | None:
        transcodes = [j for j in self.jobs if j.type == "transcode"]
        return transcodes[-1] if transcodes else None


class UploadSession(Base):
    __tablename__ = "upload_sessions"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    match_id: Mapped[int | None] = mapped_column(ForeignKey("matches.id", ondelete="CASCADE"))
    filename: Mapped[str] = mapped_column(String(255), default="")
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    offset_bytes: Mapped[int] = mapped_column(BigInteger, default=0)
    reserved_bytes: Mapped[int] = mapped_column(BigInteger, default=0)
    metadata_json: Mapped[str] = mapped_column(Text, default="{}")
    # Notes for the file (one line = one moment); turned into clips when the upload finishes.
    notes: Mapped[str] = mapped_column(Text, default="", server_default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), onupdate=func.now())
    workspace_id: Mapped[int] = _workspace_column()


class UploadRejection(Base):
    __tablename__ = "upload_rejections"

    id: Mapped[int] = mapped_column(primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    filename: Mapped[str] = mapped_column(String(255), default="")
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    free_bytes: Mapped[int] = mapped_column(BigInteger)

    user: Mapped[User | None] = relationship()


class AuditEvent(Base):
    """One user operation (see app/audit.py). `user_label` is copied so the entry stays readable after the
    account is deleted. Never holds request bodies, tokens or share codes.
    """
    __tablename__ = "audit_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), index=True)
    user_label: Mapped[str] = mapped_column(String(255), default="")
    action: Mapped[str] = mapped_column(String(64), index=True)
    label: Mapped[str] = mapped_column(String(255))
    target: Mapped[str] = mapped_column(String(255), default="")
    status_code: Mapped[int] = mapped_column(Integer)
    ip: Mapped[str] = mapped_column(String(64), default="")


class PeriodMark(Base):
    __tablename__ = "period_marks"
    __table_args__ = (UniqueConstraint("video_id", "period"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    video_id: Mapped[int] = mapped_column(ForeignKey("videos.id", ondelete="CASCADE"))
    period: Mapped[str] = mapped_column(String(10))
    time_sec: Mapped[float] = mapped_column(Float)

    video: Mapped[Video] = relationship(back_populates="marks")


class Category(Base):
    """Aliases (comma-separated) are read by the notes parser."""
    __tablename__ = "categories"

    id: Mapped[int] = mapped_column(primary_key=True)
    group_name: Mapped[str] = mapped_column(String(50))
    name: Mapped[str] = mapped_column(String(100), unique=True)
    aliases: Mapped[str] = mapped_column(Text, default="")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    is_custom: Mapped[bool] = mapped_column(Boolean, default=False)
    sort: Mapped[int] = mapped_column(Integer, default=100)

    @property
    def alias_list(self) -> list[str]:
        return [a.strip() for a in self.aliases.split(",") if a.strip()]


class League(Base):
    """The managed list of leagues. `Match.level` stays text (no foreign key); renaming a league rewrites it."""
    __tablename__ = "leagues"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100), unique=True)
    position: Mapped[int] = mapped_column(Integer, default=100)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class Tag(Base):
    """Short labels for clips ("DW", "HD"), kept by admins and coaches. `code` is stored upper-case, which makes
    the unique constraint case-insensitive; clips reference tags by id, so editing a tag changes it everywhere.
    """
    __tablename__ = "tags"

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(12), unique=True)
    name: Mapped[str] = mapped_column(String(100))
    description: Mapped[str] = mapped_column(Text, default="", server_default="")
    position: Mapped[int] = mapped_column(Integer, default=100)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


clip_tags = Table(
    "clip_tags", Base.metadata,
    Column("clip_id", ForeignKey("clips.id", ondelete="CASCADE"), primary_key=True),
    Column("tag_id", ForeignKey("tags.id", ondelete="CASCADE"), primary_key=True, index=True),
)


class Clip(Base):
    """`described_at = None` means undescribed; `described_by_id` is NULL for clips described before it was recorded."""
    __tablename__ = "clips"

    id: Mapped[int] = mapped_column(primary_key=True)
    match_id: Mapped[int] = mapped_column(ForeignKey("matches.id", ondelete="CASCADE"))
    video_id: Mapped[int] = mapped_column(ForeignKey("videos.id", ondelete="CASCADE"))
    author_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    official_id: Mapped[int | None] = mapped_column(ForeignKey("match_officials.id", ondelete="SET NULL"))
    whole_team: Mapped[bool] = mapped_column(Boolean, default=False)
    category_id: Mapped[int | None] = mapped_column(ForeignKey("categories.id", ondelete="SET NULL"))
    custom_category: Mapped[str | None] = mapped_column(String(100))
    time_sec: Mapped[float] = mapped_column(Float)
    margin_before: Mapped[float] = mapped_column(Float, default=15.0)
    margin_after: Mapped[float] = mapped_column(Float, default=15.0)
    description: Mapped[str] = mapped_column(Text, default="")
    described_at: Mapped[datetime | None] = mapped_column(DateTime)
    described_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), index=True)
    status: Mapped[str] = mapped_column(String(20), default="new")
    clip_path: Mapped[str | None] = mapped_column(String(500))  # relative to DATA_DIR
    clip_version: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), onupdate=func.now())

    match: Mapped[Match] = relationship(back_populates="clips")
    video: Mapped[Video] = relationship(back_populates="clips")
    official: Mapped[MatchOfficial | None] = relationship()
    category: Mapped[Category | None] = relationship()
    author: Mapped[User | None] = relationship(foreign_keys=[author_id])
    described_by: Mapped[User | None] = relationship(foreign_keys=[described_by_id])
    comments: Mapped[list[Comment]] = relationship(
        back_populates="clip", cascade="all, delete-orphan", order_by="Comment.id")
    ratings: Mapped[list[Rating]] = relationship(
        back_populates="clip", cascade="all, delete-orphan", order_by="Rating.id")
    tags: Mapped[list[Tag]] = relationship(secondary=clip_tags, order_by="(Tag.position, Tag.id)")

    @property
    def is_described(self) -> bool:
        return self.described_at is not None

    @property
    def category_label(self) -> str:
        if self.category is None:
            return self.custom_category or ""
        if self.category.is_custom and self.custom_category:
            return self.custom_category
        return self.category.name

    @property
    def official_label(self) -> str:
        if self.whole_team:
            return "cała obsada" if self.match.standalone else "cały zespół"
        return self.official.label if self.official else ""


class Rating(Base):
    __tablename__ = "ratings"
    __table_args__ = (
        UniqueConstraint("clip_id", "coach_id", "workspace_id"),
        CheckConstraint(_in("verdict", RATING_VERDICTS), name="verdict_valid"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    clip_id: Mapped[int] = mapped_column(ForeignKey("clips.id", ondelete="CASCADE"))
    coach_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    verdict: Mapped[str] = mapped_column(String(20))
    comment: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), onupdate=func.now())
    workspace_id: Mapped[int] = _workspace_column()

    clip: Mapped[Clip] = relationship(back_populates="ratings")
    coach: Mapped[User] = relationship()


class Comment(Base):
    """Exactly one of match_id / clip_id is set."""
    __tablename__ = "comments"
    __table_args__ = (
        CheckConstraint(
            "(match_id IS NOT NULL AND clip_id IS NULL) OR (match_id IS NULL AND clip_id IS NOT NULL)",
            name="match_or_clip"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    match_id: Mapped[int | None] = mapped_column(ForeignKey("matches.id", ondelete="CASCADE"), index=True)
    clip_id: Mapped[int | None] = mapped_column(ForeignKey("clips.id", ondelete="CASCADE"), index=True)
    author_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    body: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    edited_at: Mapped[datetime | None] = mapped_column(DateTime)
    workspace_id: Mapped[int] = _workspace_column()

    match: Mapped[Match | None] = relationship(back_populates="comments")
    clip: Mapped[Clip | None] = relationship(back_populates="comments")
    author: Mapped[User] = relationship()


class SheetElement(Base):
    """A sheet copies the name when it is created (`SheetRow.name`), so renaming, deactivating or
    deleting an element never changes existing sheets.
    """
    __tablename__ = "sheet_elements"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100), unique=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    sort: Mapped[int] = mapped_column(Integer, default=100)


class Sheet(Base):
    """The header is read from the match; elements and official columns are copies taken at creation."""
    __tablename__ = "sheets"
    __table_args__ = (
        UniqueConstraint("match_id", "coach_id", "workspace_id"),
        CheckConstraint(_in("status", SHEET_STATUSES), name="status_valid"),
        CheckConstraint("difficulty IS NULL OR " + _in("difficulty", SHEET_DIFFICULTIES), name="difficulty_valid"),
        CheckConstraint("status = 'draft' OR difficulty IS NOT NULL", name="published_has_difficulty"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    match_id: Mapped[int] = mapped_column(ForeignKey("matches.id", ondelete="CASCADE"))
    coach_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    result: Mapped[str] = mapped_column(String(50), default="", server_default="")
    difficulty: Mapped[str | None] = mapped_column(String(10))
    crew_note: Mapped[str] = mapped_column(Text, default="", server_default="")
    status: Mapped[str] = mapped_column(String(20), default="draft", server_default="draft")
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())  # set in code, only on content change
    published_at: Mapped[datetime | None] = mapped_column(DateTime)
    workspace_id: Mapped[int] = _workspace_column()

    match: Mapped[Match] = relationship(back_populates="sheets")
    coach: Mapped[User] = relationship()
    columns: Mapped[list[SheetColumn]] = relationship(
        back_populates="sheet", cascade="all, delete-orphan", order_by="SheetColumn.position")
    rows: Mapped[list[SheetRow]] = relationship(
        back_populates="sheet", cascade="all, delete-orphan", order_by="SheetRow.position")

    @property
    def is_published(self) -> bool:
        return self.status == "published"

    @property
    def edited_after_publishing(self) -> bool:
        return self.published_at is not None and self.updated_at > self.published_at


class SelfAssessment(Base):
    """A referee's own assessment of one match (one per referee, match and workspace), or a standalone one (`match_id`
    NULL) for a match that is not in the system: then the author types the header into the `league`...
    `assistant_referees` columns, which stay empty for a linked sheet. Only the author sees a draft;
    a submitted one is read-only for the author and visible to coaches and admins. `submitted_at` is kept
    when an admin returns the sheet to draft, so it shows when the sheet was first sent.
    """
    __tablename__ = "self_assessments"
    __table_args__ = (
        UniqueConstraint("match_id", "user_id", "workspace_id"),
        CheckConstraint(_in("status", SELF_ASSESSMENT_STATUSES), name="status_valid"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    match_id: Mapped[int | None] = mapped_column(ForeignKey("matches.id", ondelete="CASCADE"))
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    league: Mapped[str] = mapped_column(String(200), default="", server_default="")
    match_date: Mapped[dt.date | None] = mapped_column(Date)
    home_team: Mapped[str] = mapped_column(String(200), default="", server_default="")
    away_team: Mapped[str] = mapped_column(String(200), default="", server_default="")
    main_referee: Mapped[str] = mapped_column(String(200), default="", server_default="")
    assistant_referees: Mapped[str] = mapped_column(String(200), default="", server_default="")
    opinion: Mapped[str] = mapped_column(Text, default="", server_default="")
    good: Mapped[str] = mapped_column(Text, default="", server_default="")
    bad: Mapped[str] = mapped_column(Text, default="", server_default="")
    status: Mapped[str] = mapped_column(String(20), default="draft", server_default="draft")
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())  # set in code
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime)
    workspace_id: Mapped[int] = _workspace_column()

    match: Mapped[Match | None] = relationship(back_populates="self_assessments")
    author: Mapped[User] = relationship()
    rows: Mapped[list[SelfAssessmentClip]] = relationship(
        back_populates="self_assessment", cascade="all, delete-orphan", order_by="SelfAssessmentClip.position")

    @property
    def is_submitted(self) -> bool:
        return self.status == "submitted"

    @property
    def is_standalone(self) -> bool:
        return self.match_id is None

    @property
    def teams(self) -> str:
        if self.match is not None:
            return self.match.teams
        return f"{self.home_team or 'A'} – {self.away_team or 'B'}"

    @property
    def title(self) -> str:
        if self.match is not None:
            return self.match.title
        date_text = self.match_date.strftime("%d.%m.%Y") if self.match_date else "bez daty"
        return f"{date_text} · {self.teams}"


class SelfAssessmentClip(Base):
    """One row of the clips table. `time_label` and `name_label` are text snapshots, so the row stays
    readable after the clip is deleted (`clip_id` then becomes NULL). A clip appears at most once per sheet.
    `description` is the author's own text, copied from the clip when it was added; it never touches the clip.
    A manual row (`is_manual`, for a clip not cut in the app) has no clip either, but its time and name are
    typed by the author and are never refreshed from a clip; that is what tells it from a deleted clip's row.
    """
    __tablename__ = "self_assessment_clips"
    __table_args__ = (UniqueConstraint("self_assessment_id", "clip_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    self_assessment_id: Mapped[int] = mapped_column(ForeignKey("self_assessments.id", ondelete="CASCADE"), index=True)
    clip_id: Mapped[int | None] = mapped_column(ForeignKey("clips.id", ondelete="SET NULL"), index=True)
    position: Mapped[int] = mapped_column(Integer)
    description: Mapped[str] = mapped_column(Text, default="", server_default="")
    time_label: Mapped[str] = mapped_column(String(200), default="", server_default="")
    name_label: Mapped[str] = mapped_column(String(200), default="", server_default="")
    is_manual: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")

    self_assessment: Mapped[SelfAssessment] = relationship(back_populates="rows")
    clip: Mapped[Clip | None] = relationship()


class SheetColumn(Base):
    """Function and name are copies because the crew may change later."""
    __tablename__ = "sheet_columns"

    id: Mapped[int] = mapped_column(primary_key=True)
    sheet_id: Mapped[int] = mapped_column(ForeignKey("sheets.id", ondelete="CASCADE"), index=True)
    position: Mapped[int] = mapped_column(Integer)
    function: Mapped[str] = mapped_column(String(2))
    official_name: Mapped[str] = mapped_column(String(100), default="")
    overall: Mapped[str] = mapped_column(Text, default="", server_default="")
    recommendation: Mapped[str] = mapped_column(Text, default="", server_default="")

    sheet: Mapped[Sheet] = relationship(back_populates="columns")

    @property
    def label(self) -> str:
        return f"{self.function} · {self.official_name}"


class SheetRow(Base):
    """`element_id` only tells whether a dictionary element is in use (only an unused element can be
    deleted).
    """
    __tablename__ = "sheet_rows"

    id: Mapped[int] = mapped_column(primary_key=True)
    sheet_id: Mapped[int] = mapped_column(ForeignKey("sheets.id", ondelete="CASCADE"), index=True)
    element_id: Mapped[int | None] = mapped_column(ForeignKey("sheet_elements.id", ondelete="SET NULL"), index=True)
    position: Mapped[int] = mapped_column(Integer)
    name: Mapped[str] = mapped_column(String(100))

    sheet: Mapped[Sheet] = relationship(back_populates="rows")
    cells: Mapped[list[SheetCell]] = relationship(cascade="all, delete-orphan")


class SheetCell(Base):
    __tablename__ = "sheet_cells"
    # Deleting a sheet removes its columns (and, through ON DELETE CASCADE, their cells) before the ORM
    # deletes the cells itself; a DELETE that finds the row already gone is expected.
    __mapper_args__ = {"confirm_deleted_rows": False}

    row_id: Mapped[int] = mapped_column(ForeignKey("sheet_rows.id", ondelete="CASCADE"), primary_key=True)
    column_id: Mapped[int] = mapped_column(
        ForeignKey("sheet_columns.id", ondelete="CASCADE"), primary_key=True, index=True)
    text: Mapped[str] = mapped_column(Text, default="", server_default="")


class ShareLink(Base):
    """Only the SHA-256 hash of the code is stored; the creator sees the code once. Validity is always
    bounded (`expires_at`). A link is either a set of clips (`items`) or one whole recording (`video_id`,
    no items); SQL cannot check the second table, so `app/share.py` is the only place that creates them.
    """
    __tablename__ = "share_links"

    id: Mapped[int] = mapped_column(primary_key=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(DateTime)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime)
    view_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    video_id: Mapped[int | None] = mapped_column(ForeignKey("videos.id", ondelete="CASCADE"), index=True)

    creator: Mapped[User | None] = relationship(foreign_keys=[created_by])
    video: Mapped[Video | None] = relationship(back_populates="share_links")
    items: Mapped[list[ShareLinkClip]] = relationship(
        back_populates="link", cascade="all, delete-orphan", order_by="ShareLinkClip.position")


class ShareLinkClip(Base):
    """`position` (from 1) is stable and goes into public URLs instead of the clip id; deleting a clip
    (ON DELETE CASCADE) does not renumber the rest.
    """
    __tablename__ = "share_link_clips"
    __table_args__ = (UniqueConstraint("link_id", "position"),)

    link_id: Mapped[int] = mapped_column(ForeignKey("share_links.id", ondelete="CASCADE"), primary_key=True)
    clip_id: Mapped[int] = mapped_column(ForeignKey("clips.id", ondelete="CASCADE"), primary_key=True, index=True)
    position: Mapped[int] = mapped_column(Integer)

    link: Mapped[ShareLink] = relationship(back_populates="items")
    clip: Mapped[Clip] = relationship()


class Notification(Base):
    """Created in the transaction of the event. Deleting the target match, clip, sheet or group deletes its
    notifications (a link to it would lead nowhere); deleting a comment or rating leaves them. `match_id`
    is set for every kind except `group_added` (which sets `group_id`), `join_request` (which sets `workspace_id`; the
    actor is the person asking) and the self-assessment of a match that is not in the system, `clip_id` for clip kinds,
    `sheet_id` for sheets, `verdict` for ratings. `context_workspace_id` is where the event happened, for every kind.
    """
    __tablename__ = "notifications"
    __table_args__ = (
        CheckConstraint(_in("kind", NOTIFICATION_KINDS), name="kind_valid"),
        CheckConstraint("verdict IS NULL OR " + _in("verdict", RATING_VERDICTS), name="verdict_valid"),
        Index("ix_notifications_unread", "recipient_id", "read_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    recipient_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(20))
    actor_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    match_id: Mapped[int | None] = mapped_column(ForeignKey("matches.id", ondelete="CASCADE"), index=True)
    clip_id: Mapped[int | None] = mapped_column(ForeignKey("clips.id", ondelete="CASCADE"), index=True)
    sheet_id: Mapped[int | None] = mapped_column(ForeignKey("sheets.id", ondelete="CASCADE"), index=True)
    self_assessment_id: Mapped[int | None] = mapped_column(
        ForeignKey("self_assessments.id", ondelete="CASCADE"), index=True)
    group_id: Mapped[int | None] = mapped_column(ForeignKey("training_groups.id", ondelete="CASCADE"), index=True)
    workspace_id: Mapped[int | None] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), index=True)
    context_workspace_id: Mapped[int] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"),
                                                      server_default=str(DEFAULT_WORKSPACE_ID))
    verdict: Mapped[str | None] = mapped_column(String(20))
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    read_at: Mapped[datetime | None] = mapped_column(DateTime)

    actor: Mapped[User | None] = relationship(foreign_keys=[actor_id])
    match: Mapped[Match | None] = relationship()
    group: Mapped[TrainingGroup | None] = relationship()
    workspace: Mapped[Workspace | None] = relationship(foreign_keys=[workspace_id])
    clip: Mapped[Clip | None] = relationship()
    sheet: Mapped[Sheet | None] = relationship()
    self_assessment: Mapped[SelfAssessment | None] = relationship()

    @property
    def is_unread(self) -> bool:
        return self.read_at is None


class Job(Base):
    __tablename__ = "jobs"

    id: Mapped[int] = mapped_column(primary_key=True)
    type: Mapped[str] = mapped_column(String(20))
    status: Mapped[str] = mapped_column(String(20), default="pending")
    progress: Mapped[float] = mapped_column(Float, default=0.0)
    error: Mapped[str | None] = mapped_column(Text)
    video_id: Mapped[int | None] = mapped_column(ForeignKey("videos.id", ondelete="CASCADE"))
    clip_id: Mapped[int | None] = mapped_column(ForeignKey("clips.id", ondelete="CASCADE"))
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    started_at: Mapped[datetime | None] = mapped_column(DateTime)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime)

    video: Mapped[Video | None] = relationship(back_populates="jobs")


class Setting(Base):
    __tablename__ = "settings"

    key: Mapped[str] = mapped_column(String(100), primary_key=True)
    value: Mapped[str] = mapped_column(Text, default="")


class TrainingGroup(Base):
    """Groups only organise views: they never restrict what anybody can see."""
    __tablename__ = "training_groups"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    description: Mapped[str] = mapped_column(Text, default="", server_default="")
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    workspace_id: Mapped[int] = _workspace_column()

    members: Mapped[list[GroupMember]] = relationship(
        back_populates="group", cascade="all, delete-orphan", lazy="selectin", order_by="GroupMember.id")

    def with_role(self, role: str) -> list[GroupMember]:
        return [m for m in self.members if m.role == role]

    @property
    def coaches(self) -> list[GroupMember]:
        return self.with_role("coach")

    @property
    def referees(self) -> list[GroupMember]:
        return self.with_role("referee")


class GroupMember(Base):
    """One row per account and group, so an account is either a coach or a referee of a given group."""
    __tablename__ = "group_members"
    __table_args__ = (
        UniqueConstraint("group_id", "user_id"),
        CheckConstraint(_in("role", GROUP_ROLES), name="role_valid"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    group_id: Mapped[int] = mapped_column(ForeignKey("training_groups.id", ondelete="CASCADE"))
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    role: Mapped[str] = mapped_column(String(10))
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    group: Mapped[TrainingGroup] = relationship(back_populates="members")
    user: Mapped[User] = relationship(lazy="joined")


class TrainingSet(Base):
    """A thematic library of curated clips. Any coach or admin may edit any set; referees only view.
    Referee names are hidden in the set's views unless `show_names` is on.
    """
    __tablename__ = "training_sets"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    description: Mapped[str] = mapped_column(Text, default="", server_default="")
    show_names: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    workspace_id: Mapped[int] = _workspace_column()

    items: Mapped[list[TrainingSetClip]] = relationship(
        back_populates="training_set", cascade="all, delete-orphan", order_by="TrainingSetClip.position")
    pins: Mapped[list[TrainingSetGroup]] = relationship(
        back_populates="training_set", cascade="all, delete-orphan", order_by="TrainingSetGroup.group_id")


class TrainingSetClip(Base):
    """The primary key keeps a clip in a set at most once. Deleting the clip (e.g. with its match) removes
    the row through ON DELETE CASCADE; `position` is renumbered from 1 on every change by the app.
    `note` is the coach's own text; the clip's description is never touched.
    """
    __tablename__ = "training_set_clips"

    set_id: Mapped[int] = mapped_column(ForeignKey("training_sets.id", ondelete="CASCADE"), primary_key=True)
    clip_id: Mapped[int] = mapped_column(
        ForeignKey("clips.id", ondelete="CASCADE"), primary_key=True, index=True)
    position: Mapped[int] = mapped_column(Integer)
    note: Mapped[str] = mapped_column(Text, default="", server_default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    training_set: Mapped[TrainingSet] = relationship(back_populates="items")
    clip: Mapped[Clip] = relationship()


class TrainingSetGroup(Base):
    """Pins a set to a training group, which only highlights it in the group's view."""
    __tablename__ = "training_set_groups"

    set_id: Mapped[int] = mapped_column(ForeignKey("training_sets.id", ondelete="CASCADE"), primary_key=True)
    group_id: Mapped[int] = mapped_column(
        ForeignKey("training_groups.id", ondelete="CASCADE"), primary_key=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    training_set: Mapped[TrainingSet] = relationship(back_populates="pins")
    group: Mapped[TrainingGroup] = relationship()


class EmailPreference(Base):
    """Created on first use; no row means the defaults. An event column of NULL means "the default for the
    account's roles" (`digest.default_for`), so a role change moves the defaults of people who never
    touched the switch. `unsubscribe_token` is stored in plain text, not hashed, because every e-mail has
    to carry it again; it can only switch the digest off. `last_digest_until` is the end of the window the
    last scheduled digest covered, whether or not a message was sent.
    """
    __tablename__ = "email_preferences"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    digest_enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")
    new_clips_in_groups: Mapped[bool | None] = mapped_column(Boolean)
    new_match_in_groups: Mapped[bool | None] = mapped_column(Boolean)
    comments_and_ratings: Mapped[bool | None] = mapped_column(Boolean)
    sheet_published: Mapped[bool | None] = mapped_column(Boolean)
    group_added: Mapped[bool | None] = mapped_column(Boolean)
    self_assessment_submitted: Mapped[bool | None] = mapped_column(Boolean)
    unsubscribe_token: Mapped[str | None] = mapped_column(String(64), unique=True)
    last_digest_until: Mapped[datetime | None] = mapped_column(DateTime)


def _require_on_insert(model: type[Base], column: str) -> None:
    """These columns have a server default only so that an older image can still insert; this code must set them."""
    def check(_mapper, _connection, target) -> None:
        if getattr(target, column) is None:
            raise ValueError(f"{model.__name__}.{column} was not set")

    event.listen(model, "before_insert", check)


for _model in (Rating, Comment, Sheet, SelfAssessment):
    _require_on_insert(_model, "workspace_id")
_require_on_insert(Notification, "context_workspace_id")


# Last, so that every process that maps these tables also has the read-only rule for archived workspaces.
from app import archive  # noqa: E402,F401
