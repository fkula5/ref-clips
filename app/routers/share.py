"""Public pages: no login, session or CSRF (read-only). Routes do not use `current_user`, `render()` or
base.html: no session cookie is read or set, and no user data is shown even if the browser is logged
in. URLs carry the stable position of the clip in the link, never the clip id or file path; a recording
link has one fixed `/s/{code}/video...` set of routes. Privacy headers come from `app.privacy`.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from sqlalchemy.orm import Session
from starlette.background import BackgroundTask

from app import share
from app.db import get_db
from app.storage import storage
from app.timeutil import local
from app.web import templates

router = APIRouter()

NO_STORE = {"Cache-Control": "no-store"}
VIDEO_HEADERS = {"Cache-Control": "private, no-store"}  # Range (206) works; the browser does not keep the file


def message_page(request: Request, status_code: int, heading: str, message: str, headers: dict | None = None):
    return templates.TemplateResponse(request, "share_message.html", {"heading": heading, "message": message},
                                      status_code=status_code, headers=headers)


def gone_response(request: Request):
    """One response for a missing, expired, revoked or empty link (and any bad URL under `/s/`), so the
    cases cannot be told apart.
    """
    return message_page(request, 404, "Link jest nieaktywny",
                        "Ten link nie istnieje, wygasł albo został unieważniony. Poproś osobę, która go "
                        "przesłała, o nowy.")


def recording_gone_response(request: Request, problem: str):
    """The link itself is alive (the visitor holds a valid code), only the recording is gone."""
    return message_page(request, 410, "Nagranie jest niedostępne",
                        share.VIDEO_PROBLEMS[problem] + " Poproś osobę, która przesłała link, o nowy.",
                        NO_STORE)


@router.api_route("/s/{code}", methods=["GET", "HEAD"])
def share_page(request: Request, code: str, db: Session = Depends(get_db)):
    view = share.open_link(db, code)
    if view is None:
        recording = share.open_video_link(db, code)
        json_requested = request.headers.get("accept") == "application/json"
        if recording is None:
            if json_requested:
                return JSONResponse({"detail": "Link nie istnieje, wygasł albo został unieważniony."},
                                    status_code=404, headers=NO_STORE)
            return gone_response(request)
        if json_requested:
            if recording.problem:
                return JSONResponse({"detail": share.VIDEO_PROBLEMS[recording.problem]
                                     + " Poproś osobę, która przesłała link, o nowy."}, status_code=410, headers=NO_STORE)
            if request.method == "GET":
                share.count_view(db, recording.link.id)
            return JSONResponse({
                "recording": True, "title": recording.title, "level": recording.level, "content": recording.content,
                "filename": recording.filename, "expires": local(recording.link.expires_at), "fps": recording.fps,
            }, headers=NO_STORE)
        if recording.problem:
            return recording_gone_response(request, recording.problem)
        if request.method == "GET":
            share.count_view(db, recording.link.id)
        return templates.TemplateResponse(request, "share_video.html", {"code": code, "rec": recording},
                                          headers=NO_STORE)
    if request.method == "GET":  # only page visits count; files, Range, HEAD and ZIP do not
        share.count_view(db, view.link.id)
    if request.headers.get("accept") == "application/json":
        return JSONResponse({
            "single": view.single,
            "clips": [{"position": entry.position, "category": entry.category,
                       "level": entry.level, "filename": entry.filename} for entry in view.clips],
        }, headers=NO_STORE)
    return templates.TemplateResponse(request, "share.html", {"code": code, "view": view}, headers=NO_STORE)


def _playable_recording(request: Request, db: Session, code: str):
    """(recording, None) or (None, the response to send instead)."""
    recording = share.open_video_link(db, code)
    if recording is None:
        return None, gone_response(request)
    if recording.problem:
        return None, recording_gone_response(request, recording.problem)
    return recording, None


@router.api_route("/s/{code}/video/file", methods=["GET", "HEAD"])
def share_video_file(request: Request, code: str, db: Session = Depends(get_db)):
    recording, response = _playable_recording(request, db, code)
    if recording is None:
        return response
    return FileResponse(storage.local_path(recording.video.proxy_path), media_type="video/mp4", headers=VIDEO_HEADERS)


@router.get("/s/{code}/video/download")
def share_video_download(request: Request, code: str, db: Session = Depends(get_db)):
    recording, response = _playable_recording(request, db, code)
    if recording is None:
        return response
    return FileResponse(storage.local_path(recording.video.proxy_path), media_type="video/mp4",
                        filename=recording.filename, content_disposition_type="attachment", headers=NO_STORE)


@router.api_route("/s/{code}/clips/{position}/file", methods=["GET", "HEAD"])
def share_file(request: Request, code: str, position: str, db: Session = Depends(get_db)):
    view = share.open_link(db, code)
    entry = view.clip_at(position) if view else None
    if entry is None:
        return gone_response(request)
    return FileResponse(storage.local_path(entry.clip.clip_path), media_type="video/mp4", headers=VIDEO_HEADERS)


@router.get("/s/{code}/clips/{position}/download")
def share_download(request: Request, code: str, position: str, db: Session = Depends(get_db)):
    view = share.open_link(db, code)
    entry = view.clip_at(position) if view and view.single else None
    if entry is None:
        return gone_response(request)
    return FileResponse(storage.local_path(entry.clip.clip_path), media_type="video/mp4", filename=entry.filename,
                        content_disposition_type="attachment", headers=NO_STORE)


@router.get("/s/{code}/zip")
def share_zip(request: Request, code: str, db: Session = Depends(get_db)):
    view = share.open_link(db, code)
    if view is None or view.single:
        return gone_response(request)
    try:
        path = share.build_zip(view.clips)
    except share.ZipBusy:
        return message_page(request, 503, "Paczka jest przygotowywana",
                            "Serwer przygotowuje teraz inne paczki. Spróbuj ponownie za chwilę albo obejrzyj "
                            "klipy na stronie.", {**NO_STORE, "Retry-After": "10"})
    except share.ZipNoSpace:
        return message_page(request, 503, "Brak miejsca na paczkę",
                            "Serwer nie ma teraz miejsca na przygotowanie paczki. Spróbuj później albo obejrzyj "
                            "klipy na stronie.", {**NO_STORE, "Retry-After": "600"})
    return FileResponse(path, media_type="application/zip", filename="klipy.zip", headers=NO_STORE,
                        background=BackgroundTask(path.unlink, missing_ok=True))
