"""Filtering and paging of the activity log shown in the admin panel."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from urllib.parse import urlencode

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import audit, config
from app.models import AuditEvent, User
from app.pagination import Page, paginate, parse_page
from app.timeutil import local_tz, utcnow

PERIODS = {"24h": ("ostatnie 24 h", timedelta(hours=24)), "7d": ("ostatnie 7 dni", timedelta(days=7)),
           "30d": ("ostatnie 30 dni", timedelta(days=30))}


@dataclass
class AuditFilters:
    user_id: int | None = None
    action: str = ""
    errors_only: bool = False
    period: str = ""
    date_from: date | None = None
    date_to: date | None = None
    page: int = 1
    notes: list[str] = field(default_factory=list)

    def query(self, page: int | None = None) -> str:
        pairs = [("user", str(self.user_id) if self.user_id else ""), ("action", self.action),
                 ("errors", "1" if self.errors_only else ""), ("period", self.period),
                 ("date_from", self.date_from.isoformat() if self.date_from else ""),
                 ("date_to", self.date_to.isoformat() if self.date_to else ""),
                 ("page", str(page) if page and page > 1 else "")]
        return urlencode([(k, v) for k, v in pairs if v])


def _date(raw: str, label: str, notes: list[str]) -> date | None:
    if not raw.strip():
        return None
    try:
        return date.fromisoformat(raw.strip())
    except ValueError:
        notes.append(f"Niepoprawna data „{label}” — filtr pominięty.")
        return None


def parse_filters(params: Mapping[str, str]) -> AuditFilters:
    notes: list[str] = []
    period = params.get("period", "").strip()
    return AuditFilters(
        user_id=int(u) if (u := params.get("user", "").strip()).isdigit() else None,
        action=params.get("action", "").strip()[:64], errors_only=params.get("errors", "") in ("1", "on", "true"),
        period=period if period in PERIODS else "",
        date_from=_date(params.get("date_from", ""), "od", notes), date_to=_date(params.get("date_to", ""), "do", notes),
        page=parse_page(params.get("page")), notes=notes)


def _local_midnight_utc(day: date) -> datetime:
    return datetime.combine(day, time.min, local_tz()).astimezone(UTC).replace(tzinfo=None)


def _conditions(f: AuditFilters, now: datetime) -> list:
    where = []
    if f.user_id:
        where.append(AuditEvent.user_id == f.user_id)
    if f.action:
        where.append(AuditEvent.action == f.action)
    if f.errors_only:
        where.append(AuditEvent.status_code >= 400)
    if f.period:  # a quick period replaces the date range
        where.append(AuditEvent.created_at >= now - PERIODS[f.period][1])
        return where
    if f.date_from:
        where.append(AuditEvent.created_at >= _local_midnight_utc(f.date_from))
    if f.date_to:
        where.append(AuditEvent.created_at < _local_midnight_utc(f.date_to + timedelta(days=1)))
    return where


def events(db: Session, f: AuditFilters, now: datetime | None = None) -> tuple[list[AuditEvent], Page]:
    where = _conditions(f, now or utcnow())
    size = config.AUDIT_PAGE_SIZE
    pager = paginate(db.scalar(select(func.count()).select_from(AuditEvent).where(*where)) or 0, f.page, size)
    rows = db.scalars(select(AuditEvent).where(*where).order_by(AuditEvent.created_at.desc(), AuditEvent.id.desc())
                      .limit(size).offset(pager.offset)).all()
    return list(rows), pager


def user_choices(db: Session) -> list[tuple[int, str]]:
    """Everyone who has an entry, so the list is short and still includes former accounts' names."""
    rows = db.execute(select(User.id, User.name).where(User.id.in_(
        select(AuditEvent.user_id).where(AuditEvent.user_id.is_not(None)).distinct())).order_by(User.name))
    return [(uid, name) for uid, name in rows]


def action_choices(db: Session) -> list[tuple[str, str]]:
    present = set(db.scalars(select(AuditEvent.action).distinct()))
    return sorted(((a, audit.action_title(a)) for a in present), key=lambda pair: pair[1].lower())
