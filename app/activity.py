"""What is happening right now (admin "Trwające" tab): unfinished uploads and the worker queue. A few small
queries, because the panel polls every few seconds.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from app import archive, config, disk, health, uploads
from app.models import Clip, Job, Match, UploadSession, User, Video
from app.textutil import format_clock
from app.timeutil import utcnow

FAILURE_DAYS = 7
FAILURE_LIMIT = 20
QUEUE_LIMIT = 100
MIN_SPEED_SECONDS = 5  # the average over a shorter span is noise

WORKER_LABELS = {"ok": "działa", "stale": "nie odpowiada", "missing": "brak sygnału"}
WORKER_NAMES = {"all": "Worker (konwersje i cięcie klipów)", "transcode": "Worker konwersji",
                "cut": "Worker cięcia klipów"}


def handle(upload_id: str) -> str:
    """What the page carries instead of the tus upload id (a capability of the owner's uploads)."""
    return hashlib.sha256(upload_id.encode()).hexdigest()[:20]


def find_running_upload(db: Session, token: str) -> UploadSession | None:
    return next((up for up in db.scalars(select(UploadSession).where(
        UploadSession.offset_bytes < UploadSession.size_bytes)) if handle(up.id) == token), None)


@dataclass
class UploadRow:
    handle: str
    user_name: str
    match_id: int | None
    match_title: str
    filename: str
    size: int
    offset: int
    percent: int
    speed: float | None  # bytes per second, averaged over the whole upload
    updated_at: datetime
    idle: bool
    reserved: int  # what it holds back from new uploads now (0 when idle)
    expires_at: datetime
    archived: bool  # read-only: it cannot be continued or cancelled


@dataclass
class JobRow:
    job: Job
    kind: str
    name: str
    match_id: int | None  # None for a clip without a match: there is no match page to link to
    match_title: str
    owner: str
    percent: int
    since: datetime  # started (running) or queued (waiting)
    seconds: int
    held: bool  # waits until its archived workspace is restored


def running_uploads(db: Session, now: datetime) -> list[UploadRow]:
    rows = db.execute(
        select(UploadSession, User.name, Match)
        .join(User, User.id == UploadSession.user_id)
        .outerjoin(Match, Match.id == UploadSession.match_id)
        .where(UploadSession.offset_bytes < UploadSession.size_bytes)
        .order_by(UploadSession.updated_at.desc())).all()
    result = []
    for up, user_name, match in rows:
        idle = uploads.is_idle(up, now)
        elapsed = (up.updated_at - up.created_at).total_seconds()
        result.append(UploadRow(
            handle=handle(up.id), user_name=user_name, match_id=match.id if match else None,
            match_title=match.title if match else (
                "klip bez meczu" if uploads.meta(up).get("standalone") is not None else "mecz usunięty"), filename=up.filename, size=up.size_bytes,
            offset=up.offset_bytes, percent=int(up.offset_bytes * 100 // up.size_bytes),
            speed=up.offset_bytes / elapsed if up.offset_bytes and elapsed >= MIN_SPEED_SECONDS else None,
            updated_at=up.updated_at, idle=idle,
            reserved=0 if idle else max(0, up.reserved_bytes - up.offset_bytes),
            expires_at=uploads.expires_at(up), archived=not archive.writable(db, up)))
    return result


def _job_query():
    # A cut job points at the clip, a conversion at the recording.
    return (select(Job, Video, Match, Clip, User.name)
            .outerjoin(Clip, Clip.id == Job.clip_id)
            .join(Video, Video.id == func.coalesce(Job.video_id, Clip.video_id))
            .join(Match, Match.id == Video.match_id)
            .outerjoin(User, User.id == case((Job.type == "cut", Clip.author_id), else_=Video.created_by)))


def _job_row(job: Job, video: Video, match: Match, clip: Clip | None, owner: str | None,
             now: datetime, archived: set[int]) -> JobRow:
    waiting = job.status == "pending"
    since = (job.created_at if waiting or job.started_at is None else job.started_at)
    if job.type == "cut":
        kind, name = "Cięcie klipu", f"Klip z {format_clock(clip.time_sec) if clip else '?'} — {video.display_name}"
    else:
        kind, name = "Konwersja", video.display_name
    return JobRow(job=job, kind=kind, name=name, match_id=None if match.standalone else match.id,
                  match_title=match.title, owner=owner or "—", percent=0 if waiting else int(min(max(job.progress, 0), 1) * 100),
                  since=since, seconds=int((now - since).total_seconds()),
                  held=job.status == "pending" and match.workspace_id in archived)


def queue(db: Session, now: datetime) -> tuple[list[JobRow], list[JobRow]]:
    """Running and waiting jobs; waiting ones in the order the worker takes them (cuts first)."""
    running = db.execute(_job_query().where(Job.status == "running").order_by(Job.started_at, Job.id)).all()
    waiting = db.execute(_job_query().where(Job.status == "pending")
                         .order_by(case((Job.type == "cut", 0), else_=1), Job.id).limit(QUEUE_LIMIT)).all()
    archived = set(db.scalars(archive.ids()))
    return ([_job_row(*row, now, archived) for row in running], [_job_row(*row, now, archived) for row in waiting])


def failures(db: Session, now: datetime) -> list[JobRow]:
    since = now - timedelta(days=FAILURE_DAYS)
    rows = db.execute(_job_query().where(Job.status == "error", Job.finished_at >= since)
                      .order_by(Job.finished_at.desc(), Job.id.desc()).limit(FAILURE_LIMIT)).all()
    return [_job_row(*row, now, set()) for row in rows]


def snapshot(db: Session) -> dict:
    now = utcnow()
    running, waiting = queue(db, now)
    states = health.worker_states(db, now)
    state = health.worst_state(states.values())
    return {
        "now": now, "room": disk.room(db), "idle_minutes": config.UPLOAD_IDLE_MINUTES,
        "upload_rows": running_uploads(db, now), "running_jobs": running, "waiting_jobs": waiting,
        "failed_jobs": failures(db, now), "failure_days": FAILURE_DAYS,
        "worker_state": state, "worker_label": WORKER_LABELS.get(state, state),
        "workers": [{"role": role, "name": WORKER_NAMES[role], "state": value,
                     "label": WORKER_LABELS.get(value, value)} for role, value in states.items()],
    }
