from __future__ import annotations

import argparse
import logging
import signal
import sys
import threading
import time

from sqlalchemy import and_, case, exists, or_, select, update
from sqlalchemy.orm import Session

from app import (archive, audit, config, digest, health, invites, notify, retention, scoresheets, services, standalone,
                 uploads, video as vid)
from app.db import SessionLocal
from app.models import Clip, Job, Video
from app.storage import storage
from app.textutil import format_clock
from app.timeutil import utcnow

log = logging.getLogger("worker")
POLL_SECONDS = 2.0
JOB_TYPES = ("transcode", "cut")
LOCK_WAIT_SECONDS = 60.0
_held_locks: list = []  # open files keep their flock until the process exits


def claim_next(db: Session, types: tuple[str, ...] = JOB_TYPES) -> Job | None:
    """Cuts first (short), then conversions, oldest first within a type; only the given types. A cut
    waits until the recording is ready, and a job of an archived workspace until it is restored. The
    conditional UPDATE makes the claim atomic between workers.
    """
    ready_video = exists().where(and_(Video.id == Job.video_id, Video.status == "ready"))
    held = exists().where(and_(Video.id == Job.video_id, Video.match_id.in_(archive.match_ids())))
    candidate = db.scalar(
        select(Job.id)
        .where(Job.status == "pending", Job.type.in_(types), or_(Job.type == "transcode", ready_video), ~held)
        .order_by(case((Job.type == "cut", 0), else_=1), Job.id).limit(1)
    )
    if candidate is None:
        return None
    claimed = db.execute(
        update(Job).where(Job.id == candidate, Job.status == "pending")
        .values(status="running", started_at=utcnow())
    )
    db.commit()
    return db.get(Job, candidate) if claimed.rowcount else None


def run_transcode(db: Session, job: Job) -> None:
    video = db.get(Video, job.video_id)
    video.status = "processing"
    db.commit()
    src = storage.local_path(video.original_path)
    info = vid.probe(src)
    if video.match.standalone and (problem := standalone.duration_problem(info["duration"])):
        raise vid.FFmpegError(problem)  # normally caught when the upload finishes; this covers a missing ffprobe then
    video.duration, video.fps = info["duration"], info["fps"]
    db.commit()

    proxy_key = f"proxies/{video.id}.mp4"
    last = [0.0]

    def on_progress(value: float) -> None:
        if time.monotonic() - last[0] > 1.5:
            last[0] = time.monotonic()
            archive.require_live(db, video.match.workspace_id)  # the result would be refused anyway
            job.progress = value
            db.commit()

    proxy = storage.local_path(proxy_key)
    vid.transcode_to_proxy(src, proxy, video.duration, on_progress, src_fps=info.get("max_fps"))
    try:
        final = vid.verify_conversion(info, proxy)  # the draft's duration is authoritative
    except vid.FFmpegError as exc:
        proxy.unlink(missing_ok=True)
        raise vid.FFmpegError(f"Wynik konwersji odrzucony: {exc}. Oryginał zostaje — można ponowić.") from exc
    video.duration = final["video_duration"] or final["duration"]
    video.fps = final["fps"] or video.fps
    video.proxy_path = proxy_key
    video.proxy_bytes = storage.size(proxy_key)
    original_key, video.original_path = video.original_path, None
    video.status = "ready"
    db.commit()
    try:  # retention: the original is removed after a successful conversion and check
        storage.delete(original_key)
    except OSError:
        log.warning("Nie udało się usunąć oryginału %s", original_key)


def run_cut(db: Session, job: Job) -> None:
    clip = db.get(Clip, job.clip_id)
    if clip is None:
        return
    video = clip.video
    if video.purged_at is not None or not video.proxy_path or not storage.exists(video.proxy_path):
        # e.g. recording deleted (retention, admin panel) between marking and cutting
        raise FileNotFoundError("Pełne nagranie zostało usunięte przed wycięciem klipu.")
    if video.duration is not None and clip.time_sec > video.duration + config.CUT_OUTSIDE_TOLERANCE:
        # e.g. a moment from notes typed at upload, before the recording length was known
        raise ValueError(f"Moment poza nagraniem: {format_clock(clip.time_sec)} "
                         f"(nagranie trwa {format_clock(video.duration)})")
    if video.match.standalone:
        _place_standalone(db, clip, video)
        return
    start, end = services.clip_range(clip)
    version = clip.clip_version + 1
    key = f"clips/{clip.id}_v{version}.mp4"
    vid.cut_clip(storage.local_path(video.proxy_path), storage.local_path(key), start, end - start)
    old = clip.clip_path
    clip.clip_path, clip.clip_version = key, version
    clip.status, clip.error = "cut", None
    db.flush()
    if old and old != key:
        storage.delete(old)


def _place_standalone(db: Session, clip: Clip, video: Video) -> None:
    """The whole file is the clip and the conversion already produced it, so it is reused instead of
    encoded again. The recording is then useless (nothing else points at it) and is removed at once;
    only the clip's file stays.
    """
    key = standalone.place_clip_file(clip, video)
    old = clip.clip_path
    clip.clip_path, clip.clip_version = key, clip.clip_version + 1
    clip.status, clip.error = "cut", None
    db.flush()
    if old and old != key:
        storage.delete(old)
    try:
        retention.purge_video(db, video)
    except retention.PurgeError:
        pass  # it expires with the normal retention instead


HANDLERS = {"transcode": run_transcode, "cut": run_cut}


def process_job(db: Session, job: Job) -> None:
    job_id = job.id
    try:
        try:
            video = job.video
            if video is not None:
                archive.require_live(db, video.match.workspace_id)
            HANDLERS[job.type](db, job)
            job.status, job.progress, job.error = "done", 1.0, None
        except archive.ArchivedError:
            raise
        except Exception as exc:  # noqa: BLE001 - a task error must not kill the worker
            log.exception("Zadanie %s nie powiodło się", job_id)
            db.rollback()
            job = db.get(Job, job_id)
            job.status, job.error = "error", str(exc)[:2000]
            if job.type == "transcode" and (video := db.get(Video, job.video_id)):
                video.status, video.error = "error", job.error
            if job.type == "cut" and (clip := db.get(Clip, job.clip_id)):
                clip.status, clip.error = "error", job.error
        job.finished_at = utcnow()
        db.commit()
    except archive.ArchivedError:
        # Archived while the job ran: its result is dropped and it waits in the queue for a restore.
        db.rollback()
        log.info("Zadanie %s wstrzymane: organizacja jest zarchiwizowana", job_id)
        _requeue(db, db.get(Job, job_id))
        db.commit()


def _requeue(db: Session, job: Job) -> None:
    job.status, job.progress, job.started_at = "pending", 0.0, None
    if job.type == "transcode" and (video := db.get(Video, job.video_id)):
        with archive.writes_allowed(db):  # back to how it was queued
            video.status = "queued"
            db.flush()


def run_once(types: tuple[str, ...] = JOB_TYPES) -> bool:
    if not vid.ffmpeg_available():
        return False  # jobs wait in the queue until ffmpeg is installed
    with SessionLocal() as db:
        job = claim_next(db, types)
        if job is None:
            return False
        log.info("Zadanie %s (%s)", job.id, job.type)
        process_job(db, job)
        return True


def lock_job_types(types: tuple[str, ...], wait: float = LOCK_WAIT_SECONDS) -> None:
    """One worker per job type, enforced with a flock in the data volume (released by the kernel when the
    process dies). Holding it is what makes `recover_interrupted` safe: no other live worker can own a
    `running` job of these types. A second worker for a type that is already served exits instead.
    """
    try:
        import fcntl
    except ImportError:  # not POSIX; nothing to enforce
        return
    deadline = time.monotonic() + wait
    for job_type in types:
        handle = open(config.DATA_DIR / f"worker-{job_type}.lock", "a")
        warned = False
        while True:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    handle.close()
                    raise SystemExit(f"Inny worker już obsługuje zadania typu {job_type} — ten kończy pracę.")
                if not warned:
                    log.warning("Czekam, aż inny worker zwolni zadania typu %s", job_type)
                    warned = True
                time.sleep(1)
        _held_locks.append(handle)


def recover_interrupted(types: tuple[str, ...] = JOB_TYPES) -> None:
    """Puts back the `running` jobs of this worker's types left by a killed process. Only own types: a
    restarting cut worker must not touch a conversion the other worker is running.
    """
    with SessionLocal() as db:
        for job in db.scalars(select(Job).where(Job.status == "running", Job.type.in_(types))).all():
            _requeue(db, job)
        db.commit()


def run_maintenance() -> None:
    """Hourly and right after start: abandoned uploads, orphan clip and recording files, leftover ZIPs
    in `tmp`, old rejection entries, activity log entries and notifications, and retention (once a day; `retention.run_if_due`
    guards against a restart or second worker running it twice). A failing step does not stop the others.
    """
    steps = (uploads.cleanup_stale, uploads.prune_rejections, audit.prune, notify.prune_notifications, retention.run_if_due,
             invites.prune_registrations,
             retention.cleanup_orphan_clips, retention.cleanup_orphan_videos, retention.cleanup_tmp,
             scoresheets.cleanup_orphans)
    for step in steps:
        try:
            with SessionLocal() as db:
                step(db)
        except Exception:  # noqa: BLE001
            log.exception("Sprzątanie: krok %s nie powiódł się", step.__name__)


def heartbeat_loop(stop: threading.Event, interval: float = config.WORKER_HEARTBEAT_SECONDS,
                   role: str = "all") -> None:
    """Runs in a separate thread because an ffmpeg conversion can block the main loop for an hour. A
    write error (e.g. locked DB) does not kill the thread; only the first of a series is logged.
    """
    failing = False
    while True:
        try:
            with SessionLocal() as db:
                health.record_heartbeat(db, role=role)
            if failing:
                log.info("Znacznik życia workera znów się zapisuje")
            failing = False
        except Exception:  # noqa: BLE001
            if not failing:
                log.warning("Nie udało się zapisać znacznika życia workera", exc_info=True)
            failing = True
        if stop.wait(interval):
            return


def digest_loop(stop: threading.Event, interval: float = config.DIGEST_CHECK_SECONDS) -> None:
    """A thread of its own, like the heartbeat, so a long ffmpeg conversion in the main loop cannot delay
    the 07:00 mail. `run_due` is cheap when nothing is due and safe to repeat; a failing check only
    logs and the next one retries.
    """
    while True:
        try:
            with SessionLocal() as db:
                digest.run_due(db)
        except Exception:  # noqa: BLE001
            log.exception("Sprawdzanie podsumowania mailowego nie powiodło się")
        if stop.wait(interval):
            return


def _on_sigterm(signum, frame) -> None:
    """docker stop / systemd: kills a running ffmpeg and exits. The interrupted job stays `running` in the DB and returns to the queue at the next start (`recover_interrupted`)."""
    vid.terminate_active()
    sys.exit(128 + signum)


def main(argv: list[str] | None = None) -> None:
    """No arguments: one worker for everything (single install, local development). `--only cut` and
    `--only transcode` split the work into two processes so cuts are not stuck behind a long conversion;
    only the conversion side (or the single worker) runs maintenance and the mail digest, so they run once.
    """
    parser = argparse.ArgumentParser(prog="python -m app.worker")
    parser.add_argument("--only", choices=JOB_TYPES, help="handle only this job type")
    only = parser.parse_args(argv).only
    types = (only,) if only else JOB_TYPES
    role = only or "all"
    housekeeping = "transcode" in types
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    signal.signal(signal.SIGTERM, _on_sigterm)
    from app.initdb import init_db
    init_db()
    lock_job_types(types)
    recover_interrupted(types)
    threading.Thread(target=heartbeat_loop, args=(threading.Event(), config.WORKER_HEARTBEAT_SECONDS, role),
                     name="heartbeat", daemon=True).start()
    if housekeeping:
        threading.Thread(target=digest_loop, args=(threading.Event(),), name="digest", daemon=True).start()
    warned_at = 0.0
    maintained_at = float("-inf")
    log.info("Worker uruchomiony (%s)", role)
    while True:
        try:
            if housekeeping and time.monotonic() - maintained_at >= config.UPLOAD_CLEANUP_SECONDS:
                maintained_at = time.monotonic()
                run_maintenance()
            if run_once(types):
                continue
            if not vid.ffmpeg_available() and time.monotonic() - warned_at > 60:
                warned_at = time.monotonic()
                log.warning("Brak ffmpeg — uruchom: sudo apt install ffmpeg (zadania czekają)")
        except Exception:  # noqa: BLE001
            log.exception("Błąd pętli workera")
        time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    main()
