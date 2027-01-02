"""tus 1.0.0 (core + creation, termination, expiration). Upload-Metadata keys: filename, match_id,
content, label.
"""
from __future__ import annotations

import fcntl
from email.utils import format_datetime
from datetime import UTC

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session
from sqlalchemy.exc import InvalidRequestError
from sqlalchemy.orm.exc import StaleDataError
from starlette.requests import ClientDisconnect

from app import archive, audit, config, permissions, services, sharing, standalone, uploads, web, workspaces
from app.auth import require
from app.db import get_db
from app.models import Clip, Match, UploadSession, User
from app.storage import storage
from app.timeutil import utcnow
from app.uploads import UploadError

router = APIRouter()

TUS_VERSION = "1.0.0"
EXTENSIONS = "creation,termination,expiration"
OFFSET_TYPE = "application/offset+octet-stream"
FLUSH_BYTES = 4 * 1024 * 1024

# An upload is about one match or one workspace, so the routes check it once they know which.
signed_in = require(permissions.can_view)


def _headers(**extra: str) -> dict[str, str]:
    return {"Tus-Resumable": TUS_VERSION, **extra}


def _fail(error: UploadError) -> HTTPException:
    return HTTPException(error.status_code, error.message, headers=_headers(**error.headers))


def _http_date(value) -> str:
    return format_datetime(value.replace(tzinfo=UTC), usegmt=True)


def _upload_headers(up: UploadSession) -> dict[str, str]:
    return _headers(**{"Upload-Offset": str(up.offset_bytes), "Upload-Length": str(up.size_bytes),
                       "Upload-Expires": _http_date(uploads.expires_at(up)),
                       "Cache-Control": "no-store"})


def tus_version(request: Request) -> None:
    if request.headers.get("tus-resumable") != TUS_VERSION:
        raise HTTPException(412, "Nieobsługiwana wersja protokołu tus",
                            headers={"Tus-Resumable": TUS_VERSION, "Tus-Version": TUS_VERSION})


def _own_upload(db: Session, user: User, upload_id: str) -> UploadSession:
    """Someone else's and nonexistent uploads look the same (404); one inactive for more than 24 h is
    deleted and returns 410, unless its workspace is archived.
    """
    up = workspaces.get(db, user, UploadSession, upload_id)
    if up is None or up.user_id != user.id:
        raise _fail(UploadError(404, "Nie ma takiego wgrywania"))
    _require_role(db, user, up)
    if uploads.is_stale(up) and archive.writable(db, up):
        uploads.discard(db, up)
        raise _fail(UploadError(410, "Wgrywanie wygasło (brak aktywności przez 24 h) — zacznij od nowa"))
    return up


def _require_role(db: Session, user: User, up: UploadSession) -> None:
    if not permissions.can_create_match(user, workspaces.workspace_of(db, up)):
        raise HTTPException(403, "Brak uprawnień do tej operacji")


def _match_of(db: Session, user: User, up: UploadSession) -> Match | None:
    """None for a clip without a match, whose permission does not depend on any match."""
    if uploads.meta(up).get("standalone") is not None:
        if not permissions.can_add_standalone_clip(user, workspaces.workspace_of(db, up)):
            raise _fail(UploadError(403, "Brak uprawnień do dodawania klipów"))
        return None
    match = db.get(Match, up.match_id) if up.match_id else None
    if match is None or not permissions.can_upload_to_match(user, match):
        raise _fail(UploadError(403, "Brak uprawnień do wgrywania nagrań do tego meczu"))
    return match


@router.options("/uploads/")
def tus_options(user: User = require(permissions.can_view)):
    return Response(status_code=204, headers=_headers(**{
        "Tus-Version": TUS_VERSION, "Tus-Extension": EXTENSIONS,
        "Tus-Max-Size": str(config.UPLOAD_MAX_BYTES)}))


@router.get("/api/upload-space")
def upload_space(user: User = require(permissions.can_upload_somewhere)):
    return web.upload_space(user)


@router.post("/uploads/", dependencies=[Depends(tus_version)])
def create_upload(request: Request, db: Session = Depends(get_db), user: User = signed_in):
    h = request.headers
    if "upload-defer-length" in h:
        raise _fail(UploadError(400, "Wgrywanie bez znanego rozmiaru nie jest obsługiwane"))
    length = h.get("upload-length", "")
    if not length.isdigit():
        raise _fail(UploadError(400, "Brak nagłówka Upload-Length"))
    size = int(length)
    if size <= 0:
        raise _fail(UploadError(400, "Pusty plik"))
    if size > config.UPLOAD_MAX_BYTES:
        raise _fail(UploadError(413, f"Plik jest za duży (maksymalnie {config.UPLOAD_MAX_BYTES / config.GB:g} GB)"))
    try:
        info = uploads.parse_metadata(h.get("upload-metadata"))
        filename = (info.get("filename") or "nagranie").replace("\\", "/").rsplit("/", 1)[-1][:255]
        if info.get("standalone") == "1":
            up = _create_standalone(request, db, user, info, size, filename)
            return _created(up)
        match_id = info.get("match_id", "")
        match = workspaces.get(db, user, Match, int(match_id)) if match_id.isdigit() else None
        if match is None or match.standalone:
            raise UploadError(400, "Brak meczu w metadanych uploadu (match_id)")
        audit.annotate(request, target=f"match {match.id}")
        if not sharing.at_home(match, workspaces.current(db, user, request.state.session)):
            raise UploadError(403, sharing.HOME_ONLY_MESSAGE)
        if not permissions.can_upload_to_match(user, match):
            raise UploadError(403, "Brak uprawnień do wgrywania nagrań do tego meczu")
        try:
            content = services.normalize_content(info.get("content"))
        except services.MatchFormError as exc:
            raise UploadError(400, str(exc)) from None
        up = uploads.create_session(db, user, match, size, filename, info.get("label", "").strip()[:100],
                                    content)
    except UploadError as exc:
        raise _fail(exc) from None
    return _created(up)


def _created(up: UploadSession) -> Response:
    return Response(status_code=201, headers=_headers(**{
        "Location": f"/uploads/{up.id}", "Upload-Expires": _http_date(uploads.expires_at(up))}))


def _create_standalone(request: Request, db: Session, user: User, info: dict[str, str], size: int,
                       filename: str) -> UploadSession:
    """A clip without a match: everything the form carries is checked here, before a single byte is sent."""
    audit.annotate(request, target="clip bez meczu")
    workspace_id = workspaces.current(db, user, request.state.session)
    if workspace_id is None:
        raise UploadError(403, workspaces.NO_WORKSPACE_MESSAGE)
    if not permissions.can_add_standalone_clip(user, workspace_id):
        raise UploadError(403, "Brak uprawnień do dodawania klipów")
    if (problem := standalone.size_problem(size)):
        raise UploadError(413, problem)
    try:
        details = standalone.parse_details(db, info, workspace_id, (info.get("tags") or "").split(","))
    except standalone.StandaloneError as exc:
        raise UploadError(exc.status_code, str(exc)) from None
    return uploads.create_session(db, user, None, size, filename, "", "full", details, workspace_id)


@router.get("/uploads/{upload_id}/clip")
def conversion_state(upload_id: str, db: Session = Depends(get_db),
                     user: User = signed_in):
    """Polled by the add form after the last byte: the clip made from the upload and how far its
    conversion is.
    """
    up = _own_upload(db, user, upload_id)
    video_id = uploads.meta(up).get("video_id")
    clip = db.scalar(select(Clip).where(Clip.video_id == video_id)) if video_id else None
    if clip is None:
        if video_id:
            raise HTTPException(404, "Ten klip został usunięty")
        return {"state": "waiting"}
    job = clip.video.latest_job
    if clip.status == "error" or clip.video.status == "error":
        return {"state": "error", "clip_id": clip.id, "clip_url": f"/clips/{clip.id}",
                "message": clip.error or clip.video.error or "Konwersja się nie powiodła."}
    if clip.status == "cut":
        return {"state": "ready", "clip_id": clip.id, "clip_url": f"/clips/{clip.id}"}
    percent = int(min(max(job.progress, 0), 1) * 100) if job and job.status == "running" else 0
    return {"state": "converting", "percent": percent, "clip_id": clip.id, "clip_url": f"/clips/{clip.id}"}


class NotesIn(BaseModel):
    text: str = ""


def notes_size_guard(request: Request) -> None:
    """A too large request is rejected before the text is validated (character limit x 4 UTF-8 bytes)."""
    if int(request.headers.get("content-length") or 0) > 4 * config.NOTES_MAX_CHARS + 100:
        raise _fail(UploadError(413, "Notatki są za długie"))


@router.post("/uploads/{upload_id}/notes", dependencies=[Depends(notes_size_guard)])
def upload_notes(body: NotesIn, upload_id: str, db: Session = Depends(get_db), user: User = signed_in):
    """Resending before the end replaces the previous text."""
    up = _own_upload(db, user, upload_id)
    match = _match_of(db, user, up)
    if match is None:
        raise _fail(UploadError(400, "Do klipu bez meczu nie dodaje się notatek"))
    if not permissions.can_manage_clips(user, match):
        raise _fail(UploadError(403, "Brak uprawnień do tworzenia klipów w tym meczu"))
    try:
        uploads.set_notes(db, up, body.text)
    except UploadError as exc:
        raise _fail(exc) from None
    return {"saved": True, "lines": len([ln for ln in up.notes.splitlines() if ln.strip()])}


@router.head("/uploads/{upload_id}", dependencies=[Depends(tus_version)])
def upload_offset(upload_id: str, db: Session = Depends(get_db), user: User = signed_in):
    up = _own_upload(db, user, upload_id)
    if uploads.is_complete(up):
        try:
            uploads.finish(db, up)  # in case of an interruption right after the last byte
        except UploadError as exc:
            raise _fail(exc) from None
    return Response(status_code=200, headers=_upload_headers(up))


@router.delete("/uploads/{upload_id}", dependencies=[Depends(tus_version)])
def terminate_upload(request: Request, upload_id: str, db: Session = Depends(get_db), user: User = signed_in):
    up = workspaces.get(db, user, UploadSession, upload_id)
    if up is None or up.user_id != user.id:
        raise _fail(UploadError(404, "Nie ma takiego wgrywania"))
    _require_role(db, user, up)
    if up.match_id:
        audit.annotate(request, target=f"match {up.match_id}")
    if uploads.is_complete(up) and uploads.meta(up).get("video_id"):
        raise _fail(UploadError(409, "Wgrywanie jest już zakończone"))
    uploads.discard(db, up)
    return Response(status_code=204, headers=_headers())


@router.patch("/uploads/{upload_id}", dependencies=[Depends(tus_version)])
async def append_upload(upload_id: str, request: Request, db: Session = Depends(get_db),
                        user: User = signed_in):
    up = _own_upload(db, user, upload_id)
    _match_of(db, user, up)
    if request.headers.get("content-type", "").split(";")[0].strip().lower() != OFFSET_TYPE:
        raise _fail(UploadError(415, f"Content-Type musi być {OFFSET_TYPE}"))
    offset = request.headers.get("upload-offset", "")
    if not offset.isdigit():
        raise _fail(UploadError(400, "Brak nagłówka Upload-Offset"))
    if int(offset) != up.offset_bytes:
        raise _fail(UploadError(409, "Niezgodny offset — odpytaj o aktualny (HEAD) i wznów od niego",
                                {"Upload-Offset": str(up.offset_bytes)}))
    if uploads.is_complete(up):
        raise _fail(UploadError(409, "Wgrywanie jest już zakończone", {"Upload-Offset": str(up.offset_bytes)}))
    remaining = up.size_bytes - up.offset_bytes
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > remaining:
        raise _fail(UploadError(413, "Dane przekraczają zadeklarowany rozmiar pliku"))

    fh = storage.open_update(uploads.part_key(up.id))
    try:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)  # one PATCH at a time per upload
        except OSError:
            raise _fail(UploadError(409, "To wgrywanie jest właśnie dopisywane innym żądaniem")) from None
        try:  # a parallel PATCH may have finished just before the lock was acquired
            db.refresh(up)
        except InvalidRequestError:  # row deleted (cancel / match deletion)
            storage.delete(uploads.part_key(up.id))  # open_update may have created an empty file
            raise _fail(UploadError(404, "Wgrywanie zostało przerwane")) from None
        if uploads.is_complete(up):  # a second PATCH completed the upload (file already moved)
            storage.delete(uploads.part_key(up.id))
            raise _fail(UploadError(409, "Wgrywanie jest już zakończone", {"Upload-Offset": str(up.offset_bytes)}))
        if int(offset) != up.offset_bytes:
            raise _fail(UploadError(409, "Niezgodny offset — odpytaj o aktualny (HEAD) i wznów od niego",
                                    {"Upload-Offset": str(up.offset_bytes)}))
        if declared.isdigit() and int(declared) > up.size_bytes - up.offset_bytes:
            raise _fail(UploadError(413, "Dane przekraczają zadeklarowany rozmiar pliku"))
        try:
            uploads.check_resume_space(db, up)
        except UploadError as exc:
            raise _fail(exc) from None
        fh.truncate(up.offset_bytes)  # drops leftovers from an interrupted write
        fh.seek(up.offset_bytes)
        overflow = disconnected = False
        buffer = bytearray()
        try:
            async for chunk in request.stream():
                if up.offset_bytes + len(buffer) + len(chunk) > up.size_bytes:
                    overflow = True
                    break
                buffer += chunk
                if len(buffer) >= FLUSH_BYTES:
                    await run_in_threadpool(_append, db, up, fh, bytes(buffer))
                    buffer.clear()
        except ClientDisconnect:
            disconnected = True
        except archive.ArchivedError:  # archived while the file was streaming
            buffer.clear()
            raise
        finally:
            if buffer:  # also keep what already arrived (resume starts from there)
                _append(db, up, fh, bytes(buffer))
    except OSError:
        raise _fail(UploadError(507, uploads.NO_SPACE_MESSAGE)) from None
    except (StaleDataError, InvalidRequestError):  # cancelled (user's DELETE or admin) while appending; the
        # final flush in `finally` then fails on the already rolled back session
        db.rollback()
        raise _fail(UploadError(404, "Wgrywanie zostało przerwane")) from None
    finally:
        fh.close()
    if overflow:
        raise _fail(UploadError(413, "Dane przekraczają zadeklarowany rozmiar pliku"))
    if disconnected:
        return Response(status_code=204, headers=_upload_headers(up))
    if uploads.is_complete(up):
        try:
            await run_in_threadpool(uploads.finish, db, up)
        except UploadError as exc:
            raise _fail(exc) from None
    return Response(status_code=204, headers=_upload_headers(up))


def _append(db: Session, up: UploadSession, fh, data: bytes) -> None:
    """Appends and stores the new offset (so HEAD after a drop tells the truth)."""
    try:
        fh.write(data)
        fh.flush()
    except OSError:
        fh.truncate(up.offset_bytes)
        raise
    up.offset_bytes += len(data)
    up.updated_at = utcnow()
    db.commit()
