"""The file grows in `uploads/tus-<id>.part`; after the last byte a Video and a conversion job are
created and the file gets its final name. The session row stays until cleanup (24 h), so a client
that missed the reply to the last PATCH sees the full size via HEAD.
"""
from __future__ import annotations

import base64
import binascii
import json
import logging
import secrets
import time
from datetime import datetime, timedelta

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app import archive, audit, config, permissions, services, standalone, workspaces
from app import video as vid
from app.models import DEFAULT_WORKSPACE_ID, Match, UploadRejection, UploadSession, User, Video
from app.storage import storage
from app.textutil import safe_filename
from app.timeutil import utcnow

log = logging.getLogger("uploads")

NO_SPACE_MESSAGE = "Brak miejsca na serwerze, spróbuj później."


class UploadError(Exception):
    def __init__(self, status_code: int, message: str, headers: dict[str, str] | None = None):
        super().__init__(message)
        self.status_code, self.message, self.headers = status_code, message, headers or {}


def part_key(upload_id: str) -> str:
    return f"uploads/tus-{upload_id}.part"


def is_complete(up: UploadSession) -> bool:
    return up.offset_bytes >= up.size_bytes


def expires_at(up: UploadSession):
    return up.updated_at + timedelta(hours=config.UPLOAD_STALE_HOURS)


def is_stale(up: UploadSession) -> bool:
    return utcnow() > expires_at(up)


def idle_cutoff(now: datetime | None = None) -> datetime:
    return (now or utcnow()) - timedelta(minutes=config.UPLOAD_IDLE_MINUTES)


def is_idle(up: UploadSession, now: datetime | None = None) -> bool:
    """Silent for longer than UPLOAD_IDLE_MINUTES: its reservation no longer counts (see `reserved_bytes`)."""
    return up.updated_at < idle_cutoff(now)


def meta(up: UploadSession) -> dict:
    try:
        return json.loads(up.metadata_json or "{}")
    except ValueError:
        return {}


def parse_metadata(header: str | None) -> dict[str, str]:
    result: dict[str, str] = {}
    for pair in (header or "").split(","):
        pair = pair.strip()
        if not pair:
            continue
        key, _, value = pair.partition(" ")
        try:
            result[key] = base64.b64decode(value.strip(), validate=True).decode("utf-8") if value.strip() else ""
        except (binascii.Error, UnicodeDecodeError):
            raise UploadError(400, "Nieprawidłowy nagłówek Upload-Metadata") from None
    return result


def active_upload(db: Session, user: User) -> UploadSession | None:
    """The unfinished upload the user can still continue: one left in a workspace they were removed from, or in
    an archived one, must not block a new one.
    """
    query = select(UploadSession).where(
        UploadSession.user_id == user.id, UploadSession.offset_bytes < UploadSession.size_bytes,
        workspaces.outside(UploadSession, archive.ids()))
    if not user.is_admin:
        query = query.where(workspaces.belongs(UploadSession, workspaces.memberships(user.id)))
    return db.scalar(query)


def reserved_bytes(db: Session) -> int:
    """Space already promised: unwritten bytes of active uploads (incl. room for the draft) plus drafts
    of originals waiting for or in conversion. An idle upload promises nothing: the bytes it already wrote
    are on the disk (so they are not free), and resuming re-checks the room (`check_resume_space`).
    """
    pending = db.scalar(select(func.coalesce(func.sum(
        UploadSession.reserved_bytes - UploadSession.offset_bytes), 0)).where(
        UploadSession.offset_bytes < UploadSession.size_bytes,
        UploadSession.updated_at >= idle_cutoff(),
        workspaces.outside(UploadSession, archive.ids()))) or 0
    converting = db.scalar(select(func.count()).select_from(Video).where(
        Video.original_path.is_not(None), Video.status.in_(("queued", "processing")),
        Video.match_id.not_in(archive.match_ids()))) or 0  # held until restored (app/worker.py)
    return int(pending) + converting * config.DRAFT_RESERVE_BYTES


def acceptable_bytes(db: Session, user: User | None = None) -> int:
    """Largest file `check_space` would accept now. The user's own unfinished upload does not count: picking
    the same file again restarts it and frees its reservation."""
    free, reserved = storage.free_bytes(), reserved_bytes(db)
    own = active_upload(db, user) if user is not None else None
    if own is not None:
        if not is_idle(own):  # an idle upload is not in `reserved` to begin with
            reserved -= max(0, own.reserved_bytes - own.offset_bytes)
        free += own.offset_bytes
    return max(0, free - reserved - config.DRAFT_RESERVE_BYTES - config.DISK_SAFETY_BYTES)


def _require_room(db: Session, need: int, *, size: int, user_id: int | None, filename: str) -> None:
    free = storage.free_bytes()
    if free < need:
        log.warning("Odrzucono upload %d B: wolne %d B, potrzeba %d B", size, free, need)
        db.add(UploadRejection(created_at=utcnow(), user_id=user_id, filename=filename[:255],
                               size_bytes=size, free_bytes=free))
        db.commit()
        raise UploadError(507, NO_SPACE_MESSAGE)


def check_space(db: Session, size: int, user: User | None = None, filename: str = "") -> None:
    """A rejection is stored (time, size, user) so the admin panel can warn about a full disk."""
    need = size + config.DRAFT_RESERVE_BYTES + config.DISK_SAFETY_BYTES + reserved_bytes(db)
    _require_room(db, need, size=size, user_id=user.id if user else None, filename=filename)


def check_resume_space(db: Session, up: UploadSession) -> None:
    """Before an idle upload streams again: the rest of the file must fit next to what others reserved
    meanwhile. Touching `updated_at` takes the reservation back at once, so two idle uploads resuming
    together cannot both pass on the same free space.
    """
    if not is_idle(up):
        return
    need = (up.size_bytes - up.offset_bytes) + config.DRAFT_RESERVE_BYTES + config.DISK_SAFETY_BYTES \
        + reserved_bytes(db)
    _require_room(db, need, size=up.size_bytes, user_id=up.user_id, filename=up.filename)
    up.updated_at = utcnow()
    db.commit()


def prune_rejections(db: Session) -> int:
    cutoff = utcnow() - timedelta(days=config.REJECTION_KEEP_DAYS)
    removed = db.execute(delete(UploadRejection).where(UploadRejection.created_at < cutoff)).rowcount
    db.commit()
    return removed


def delete_rejection(db: Session, rejection_id: int) -> bool:
    removed = db.execute(delete(UploadRejection).where(UploadRejection.id == rejection_id)).rowcount
    db.commit()
    return bool(removed)


def clear_rejections(db: Session) -> int:
    removed = db.execute(delete(UploadRejection)).rowcount
    db.commit()
    return removed


def discard(db: Session, up: UploadSession) -> None:
    key = part_key(up.id)
    db.delete(up)
    db.commit()
    storage.delete(key)


def create_session(db: Session, user: User, match: Match | None, size: int, filename: str,
                   label: str, content: str, details: standalone.Details | None = None,
                   workspace_id: int = DEFAULT_WORKSPACE_ID) -> UploadSession:
    """One unfinished upload per user: the same file (match, name, size) restarts, a different one gives
    an error with the upload to cancel. A clip without a match has no `match`: its `details` wait in the
    session until the file arrives (the carrier match is only created then).
    """
    match_id = match.id if match else None
    workspace_id = match.workspace_id if match is not None else workspace_id
    archive.require_live(db, workspace_id)
    previous = active_upload(db, user)
    if previous is not None:
        if (previous.match_id, previous.filename, previous.size_bytes) == (match_id, filename, size):
            discard(db, previous)
        else:
            raise UploadError(
                409, f"Masz niedokończone wgrywanie pliku „{previous.filename}”. Dokończ je (wybierz "
                     "ten sam plik) albo je przerwij.", {"X-Active-Upload": f"/uploads/{previous.id}"})
    check_space(db, size, user, filename)
    info: dict = {"label": label, "content": content}
    if details is not None:
        info["standalone"] = details.to_json()
    up = UploadSession(
        id=secrets.token_hex(16), user_id=user.id, match_id=match_id, filename=filename,
        size_bytes=size, offset_bytes=0, reserved_bytes=size + config.DRAFT_RESERVE_BYTES,
        metadata_json=json.dumps(info), updated_at=utcnow())
    up.workspace_id = workspace_id
    db.add(up)
    db.commit()
    storage.open_update(part_key(up.id)).close()
    return up


def _check_standalone_file(db: Session, up: UploadSession) -> None:
    """Rejects a file that is not a video or is longer than a clip may be, before anything is created.
    Without ffmpeg the worker repeats the duration check once it can probe the file.
    """
    if not vid.ffmpeg_available():
        return
    try:
        info = vid.probe(storage.local_path(part_key(up.id)))
    except vid.FFmpegError:
        discard(db, up)
        raise UploadError(422, "Nie udało się odczytać tego pliku jako wideo. "
                               "Wybierz plik w popularnym formacie (MP4, MOV, MKV).") from None
    if (problem := standalone.duration_problem(info["duration"])):
        discard(db, up)
        raise UploadError(422, problem)


def finish(db: Session, up: UploadSession) -> Video | None:
    info = meta(up)
    if info.get("video_id"):  # already finished (the recording may have been deleted)
        return db.get(Video, info["video_id"])
    archive.require_live(db, workspaces.workspace_of(db, up))
    details = standalone.Details.from_json(info["standalone"]) if info.get("standalone") else None
    if details is None and (not up.match_id or db.get(Match, up.match_id) is None):
        discard(db, up)
        raise UploadError(410, "Mecz został usunięty")
    if storage.size(part_key(up.id)) != up.size_bytes:
        raise UploadError(500, "Rozmiar zapisanego pliku nie zgadza się z zadeklarowanym")
    if details is not None:
        _check_standalone_file(db, up)

    def new_video(match: Match) -> Video:
        video = Video(match_id=match.id, label=info.get("label", ""), original_filename=up.filename,
                      status="queued", size_bytes=up.size_bytes, created_by=up.user_id,
                      expires_at=services.video_expiry(db))
        db.add(video)
        db.flush()
        key = f"uploads/{video.id}_{safe_filename(up.filename, 'nagranie')}"
        storage.local_path(part_key(up.id)).replace(storage.local_path(key))
        video.original_path = key
        return video

    if details is not None:
        author = db.get(User, up.user_id)
        match, video, clip = standalone.create_clip(db, author, details, new_video, up.workspace_id)
        services.queue_transcode(db, video)
        target = f"video {video.id}, clip {clip.id}"
    else:
        video = new_video(db.get(Match, up.match_id))
        services.set_content(db, video, info.get("content", "full"))
        services.queue_transcode(db, video)
        target = f"video {video.id}, match {video.match_id}"
    info["video_id"] = video.id
    if details is None:
        apply_notes(db, up, video, info)
    up.metadata_json = json.dumps(info)
    up.updated_at = utcnow()
    db.commit()
    audit.record(user_id=up.user_id, action=audit.UPLOAD_FINISHED[0], label=audit.UPLOAD_FINISHED[1],
                 target=target)
    return video


def set_notes(db: Session, up: UploadSession, text: str) -> None:
    """A separate request after the session is created (tus headers have size limits). If the file is
    already uploaded (a small file outran the request), the clips are created at once.
    """
    try:
        text = services.clean_notes(text)
    except services.NotesTooLong as exc:
        raise UploadError(413, str(exc)) from None
    info = meta(up)
    if info.get("notes_applied") is not None:
        raise UploadError(409, "Notatki z tego wgrywania zostały już zamienione na klipy — "
                               "dodaj kolejne przyciskiem „Wklej notatki” przy nagraniu")
    up.notes = text
    video = db.get(Video, info["video_id"]) if info.get("video_id") else None
    if video is not None:
        apply_notes(db, up, video, info)
        up.metadata_json = json.dumps(info)
    db.commit()


def apply_notes(db: Session, up: UploadSession, video: Video, info: dict) -> int:
    """Clips are undescribed; referee and category are set if the parser recognised them. Cutting waits
    for the draft; a moment outside the recording (length known only after conversion) ends as a clip
    error. Idempotent (flag in metadata).
    """
    if info.get("notes_applied") is not None or not up.notes.strip():
        return 0
    user = db.get(User, up.user_id)
    if user is None or not permissions.can_manage_clips(user, video.match):
        log.warning("Pominięto notatki uploadu %s: brak uprawnień autora do klipów meczu", up.id)
        info["notes_applied"] = 0
        return 0
    created = 0
    for row in services.parse_for_match(db, video.match, up.notes):
        if not row.ok:
            continue
        category = services.category_by_name(db, row.category)
        services.create_clip(db, video, user, time_sec=row.time_sec, official_id=row.referee_id,
                             category_id=category.id if category else None, description=row.description)
        created += 1
    info["notes_applied"] = created
    return created


def cleanup_stale(db: Session) -> int:
    cutoff = utcnow() - timedelta(hours=config.UPLOAD_STALE_HOURS)
    stale = db.scalars(select(UploadSession).where(
        UploadSession.updated_at < cutoff, workspaces.outside(UploadSession, archive.ids()))).all()
    keys = [part_key(up.id) for up in stale]
    for up in stale:
        db.delete(up)
    db.commit()
    for key in keys:
        storage.delete(key)
    removed = len(keys)
    known = set(db.scalars(select(UploadSession.id)))
    orphan_cutoff = time.time() - config.UPLOAD_STALE_HOURS * 3600
    for path in (config.DATA_DIR / "uploads").glob("tus-*.part"):
        upload_id = path.name[len("tus-"):-len(".part")]
        if upload_id not in known and path.stat().st_mtime < orphan_cutoff:
            path.unlink(missing_ok=True)
    if removed:
        log.info("Usunięto nieaktywne uploady: %d", removed)
    return removed
