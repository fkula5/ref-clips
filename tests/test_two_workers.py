import json
import os
import re
import subprocess
import sys
import threading
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app import config, health, services, standalone, worker
from app import video as vid
from app.db import SessionLocal
from app.models import Job, Video
from app.timeutil import utcnow
from tests.helpers import JSON, make_match, make_ready_video

ROOT = Path(__file__).resolve().parent.parent


def _converting(db, match):
    video = Video(match_id=match.id, status="queued", original_path="uploads/a.mp4")
    db.add(video)
    db.flush()
    services.enqueue(db, "transcode", video_id=video.id)
    return video


def _cut(db, match):
    ready = make_ready_video(db, match)
    clip = services.create_clip(db, ready, None, time_sec=30)
    return clip


# --- claiming -----------------------------------------------------------------------------------

def test_claim_only_takes_the_given_types(db):
    match = make_match(db)
    _converting(db, match)
    clip = _cut(db, match)
    db.commit()
    assert worker.claim_next(db, ("cut",)).clip_id == clip.id
    assert worker.claim_next(db, ("cut",)) is None
    assert worker.claim_next(db, ("transcode",)).type == "transcode"
    assert worker.claim_next(db, ("transcode",)) is None


def test_default_claims_everything_cuts_first(db):
    match = make_match(db)
    _converting(db, match)
    _cut(db, match)
    db.commit()
    assert [worker.claim_next(db).type, worker.claim_next(db).type] == ["cut", "transcode"]


def test_cut_worker_ignores_a_cut_waiting_for_its_conversion(db):
    """A clip without a match: its cut job exists from the start but needs the converted file."""
    match = make_match(db)
    video = _converting(db, match)
    video.status = "processing"
    clip = services.create_clip(db, video, None, time_sec=1)
    db.commit()
    assert worker.claim_next(db, ("cut",)) is None
    assert clip.status == "queued"


def test_two_workers_never_claim_the_same_job(db):
    match = make_match(db)
    for _ in range(30):
        _converting(db, match)
    db.commit()
    claimed: list[list[int]] = [[], []]

    def run(slot):
        with SessionLocal() as session:
            while (job := worker.claim_next(session, ("transcode",))) is not None:
                claimed[slot].append(job.id)

    threads = [threading.Thread(target=run, args=(i,)) for i in range(2)]
    [t.start() for t in threads]
    [t.join(timeout=60) for t in threads]
    everything = claimed[0] + claimed[1]
    assert len(everything) == 30 and len(set(everything)) == 30


def test_losing_the_claim_race_returns_none(db, monkeypatch):
    """Another worker takes the candidate between the SELECT and the conditional UPDATE."""
    match = make_match(db)
    _converting(db, match)
    db.commit()
    real_scalar = db.scalar

    def scalar_then_steal(*args, **kwargs):
        result = real_scalar(*args, **kwargs)
        with SessionLocal() as other:
            assert worker.claim_next(other, ("transcode",)).id == result
        return result

    monkeypatch.setattr(db, "scalar", scalar_then_steal)
    assert worker.claim_next(db, ("transcode",)) is None


# --- recovery -----------------------------------------------------------------------------------

def _running_pair(db):
    match = make_match(db)
    converting = Video(match_id=match.id, status="processing", original_path="uploads/a.mp4")
    db.add(converting)
    db.flush()
    transcode = Job(type="transcode", status="running", progress=0.4, video_id=converting.id)
    clip = _cut(db, match)
    cut = db.scalar(select(Job).where(Job.clip_id == clip.id))
    cut.status, cut.progress = "running", 0.5
    db.add(transcode)
    db.commit()
    return converting, transcode, cut


def test_cut_worker_restart_leaves_a_running_conversion_alone(db):
    converting, transcode, cut = _running_pair(db)
    worker.recover_interrupted(("cut",))
    db.expire_all()
    assert cut.status == "pending" and cut.progress == 0.0
    assert transcode.status == "running" and transcode.progress == 0.4
    assert converting.status == "processing"


def test_conversion_worker_restart_leaves_a_running_cut_alone(db):
    converting, transcode, cut = _running_pair(db)
    worker.recover_interrupted(("transcode",))
    db.expire_all()
    assert transcode.status == "pending" and converting.status == "queued"
    assert cut.status == "running" and cut.progress == 0.5


def test_single_worker_recovers_everything(db):
    converting, transcode, cut = _running_pair(db)
    worker.recover_interrupted()
    db.expire_all()
    assert (transcode.status, cut.status, converting.status) == ("pending", "pending", "queued")


@pytest.fixture()
def locks(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    held: list = []
    monkeypatch.setattr(worker, "_held_locks", held)
    yield held
    for handle in held:
        handle.close()


def test_second_worker_for_a_type_exits(locks):
    worker.lock_job_types(("cut",))
    with pytest.raises(SystemExit, match="cut"):
        worker.lock_job_types(("cut",), wait=0.05)
    worker.lock_job_types(("transcode",), wait=0.05)  # another type is free


def test_all_worker_conflicts_with_a_single_purpose_one(locks):
    worker.lock_job_types(("cut",))
    with pytest.raises(SystemExit):
        worker.lock_job_types(worker.JOB_TYPES, wait=0.05)


def test_lock_is_released_when_the_process_dies(tmp_path):
    prefix = ("import sys; from pathlib import Path; from app import config, worker; "
              "config.DATA_DIR = Path(sys.argv[1]); ")
    env = {**os.environ, "REFCLIPS_DATA_DIR": str(tmp_path)}

    def try_lock():
        return subprocess.run([sys.executable, "-c", prefix + "worker.lock_job_types(('cut',), wait=0.1)", str(tmp_path)],
                              cwd=ROOT, env=env, capture_output=True).returncode

    holder = subprocess.Popen(
        [sys.executable, "-c", prefix + "import time; worker.lock_job_types(('cut',)); print('held', flush=True); time.sleep(60)",
         str(tmp_path)], cwd=ROOT, env=env, stdout=subprocess.PIPE, text=True)
    try:
        assert holder.stdout.readline().strip() == "held"
        assert try_lock() != 0
    finally:
        holder.kill()
        holder.wait()
    assert try_lock() == 0


# --- what each worker process runs --------------------------------------------------------------

class _Stop(BaseException):
    pass


@pytest.fixture()
def loop(monkeypatch):
    """Runs worker.main() up to the first job poll and records what it started."""
    import app.initdb
    seen = SimpleNamespace(maintenance=0, threads=[], locked=None, recovered=None, polled=None)
    monkeypatch.setattr(app.initdb, "init_db", lambda: None)
    monkeypatch.setattr(worker.signal, "signal", lambda *a: None)
    monkeypatch.setattr(worker, "lock_job_types", lambda types: setattr(seen, "locked", types))
    monkeypatch.setattr(worker, "recover_interrupted", lambda types: setattr(seen, "recovered", types))
    monkeypatch.setattr(worker, "run_maintenance", lambda: setattr(seen, "maintenance", seen.maintenance + 1))

    class FakeThread:
        def __init__(self, target, args=(), **kw):
            seen.threads.append((target.__name__, args))

        def start(self):
            pass

    def poll(types):
        seen.polled = types
        raise _Stop

    monkeypatch.setattr(worker.threading, "Thread", FakeThread)
    monkeypatch.setattr(worker, "run_once", poll)

    def run(*argv):
        with pytest.raises(_Stop):
            worker.main(list(argv))
        return seen

    return run


def test_default_worker_does_everything(loop):
    seen = loop()
    assert seen.polled == seen.locked == seen.recovered == ("transcode", "cut")
    assert seen.maintenance == 1
    assert [name for name, _ in seen.threads] == ["heartbeat_loop", "digest_loop"]
    assert seen.threads[0][1][2] == "all"


def test_transcode_worker_runs_the_maintenance(loop):
    seen = loop("--only", "transcode")
    assert seen.polled == seen.recovered == ("transcode",)
    assert seen.maintenance == 1
    assert [name for name, _ in seen.threads] == ["heartbeat_loop", "digest_loop"]
    assert seen.threads[0][1][2] == "transcode"


def test_cut_worker_runs_no_maintenance_and_no_digest(loop):
    seen = loop("--only", "cut")
    assert seen.polled == seen.recovered == seen.locked == ("cut",)
    assert seen.maintenance == 0
    assert [name for name, _ in seen.threads] == ["heartbeat_loop"]
    assert seen.threads[0][1][2] == "cut"


# --- heartbeat and /health ----------------------------------------------------------------------

@pytest.fixture()
def two_roles(monkeypatch):
    monkeypatch.setattr(config, "WORKER_ROLES", ("transcode", "cut"))


def test_single_worker_install_stays_healthy_without_a_cut_worker(anon_client, db):
    health.record_heartbeat(db)  # role "all"
    r = anon_client.get("/health")
    assert r.status_code == 200 and r.json() == {"status": "ok"}


def test_both_workers_beating_is_healthy(anon_client, db, two_roles):
    health.record_heartbeat(db, role="transcode")
    health.record_heartbeat(db, role="cut")
    assert anon_client.get("/health").json() == {"status": "ok"}


def test_missing_cut_worker_is_reported(anon_client, db, two_roles):
    health.record_heartbeat(db, role="transcode")
    r = anon_client.get("/health")
    assert r.status_code == 503
    assert r.json() == {"status": "error", "checks": {
        "db": "ok", "worker": "missing", "worker_transcode": "ok", "worker_cut": "missing", "disk": "ok"}}


def test_stale_cut_worker_is_reported(anon_client, db, two_roles):
    health.record_heartbeat(db, role="transcode")
    health.record_heartbeat(db, utcnow() - timedelta(seconds=config.HEALTH_WORKER_STALE_SECONDS + 5), role="cut")
    checks = anon_client.get("/health").json()["checks"]
    assert checks["worker"] == "stale" and checks["worker_cut"] == "stale" and checks["worker_transcode"] == "ok"


def test_an_all_worker_does_not_stand_in_for_the_configured_roles(anon_client, db, two_roles):
    health.record_heartbeat(db)
    assert anon_client.get("/health").status_code == 503


def test_roles_have_separate_heartbeat_rows(db):
    for role in ("all", "transcode", "cut", "cut"):
        health.record_heartbeat(db, role=role)
    assert health.heartbeat_key("all") == health.HEARTBEAT_KEY
    assert sorted(db.scalars(select(health.Setting.key).where(health.Setting.key.like("worker_heartbeat%")))) == [
        "worker_heartbeat", "worker_heartbeat:cut", "worker_heartbeat:transcode"]


def test_heartbeat_loop_beats_for_its_role(db, monkeypatch):
    stop = threading.Event()
    real = health.record_heartbeat

    def once(session, now=None, role="all"):
        real(session, now, role)
        stop.set()

    monkeypatch.setattr(health, "record_heartbeat", once)
    worker.heartbeat_loop(stop, 0.01, "cut")
    assert health.role_state(db, "cut") == "ok" and health.role_state(db, "transcode") == "missing"


def test_container_healthcheck_per_role(db, two_roles):
    assert health.main(["health", "worker", "cut"]) == 1
    health.record_heartbeat(db, role="cut")
    assert health.main(["health", "worker", "cut"]) == 0
    assert health.main(["health", "worker", "transcode"]) == 1
    assert health.main(["health", "worker"]) == 1  # without a role: every expected worker
    health.record_heartbeat(db, role="transcode")
    assert health.main(["health", "worker"]) == 0
    assert health.main(["health", "worker", "bogus"]) == 2


def test_roles_from_the_environment(tmp_path):
    def roles(value):
        out = subprocess.run([sys.executable, "-c", "from app import config; print(config.WORKER_ROLES)"], cwd=ROOT,
                             capture_output=True, text=True, check=True,
                             env={**os.environ, "REFCLIPS_DATA_DIR": str(tmp_path), "REFCLIPS_WORKER_ROLES": value})
        return out.stdout.strip()
    assert roles("transcode, Cut,bogus,cut") == "('transcode', 'cut')"
    assert roles("") == roles("nonsense") == "('all',)"


# --- activity panel -----------------------------------------------------------------------------

def worker_states(client) -> dict[str, str]:
    data = client.get("/admin/activity", headers=JSON).json()
    return {w["role"]: w["state"] for w in data["workers"]}


def test_activity_tab_shows_both_workers(client, db, two_roles):
    assert worker_states(client) == {"transcode": "missing", "cut": "missing"}
    health.record_heartbeat(db, role="transcode")
    assert worker_states(client) == {"transcode": "ok", "cut": "missing"}
    assert client.get("/admin/activity", headers=JSON).json()["worker"]["state"] == "missing"
    health.record_heartbeat(db, role="cut")
    data = client.get("/admin/activity", headers=JSON).json()
    assert worker_states(client) == {"transcode": "ok", "cut": "ok"} and data["worker"]["state"] == "ok"
    assert [w["name"] for w in data["workers"]] == ["Worker konwersji", "Worker cięcia klipów"]


def test_activity_json_lists_the_workers(client, db, two_roles):
    health.record_heartbeat(db, role="transcode")
    payload = client.get("/admin/activity", headers=JSON).json()
    assert [(w["role"], w["state"]) for w in payload["workers"]] == [("transcode", "ok"), ("cut", "missing")]
    assert payload["worker"]["state"] == "missing"


# --- resources and shared state -----------------------------------------------------------------

def test_cut_command_limits_encoder_threads(monkeypatch):
    cmd = vid.build_cut_command("ffmpeg", Path("in.mp4"), Path("out.mp4"), 1, 2)
    assert cmd[cmd.index("-threads") + 1] == str(config.CUT_THREADS) == "2"
    monkeypatch.setattr(config, "CUT_THREADS", 0)
    assert "-threads" not in vid.build_cut_command("ffmpeg", Path("in.mp4"), Path("out.mp4"), 1, 2)
    assert "-threads" not in vid.build_transcode_command("ffmpeg", Path("in.mov"), Path("out.mp4"))


def test_linked_standalone_clip_is_fresh_for_the_orphan_cleanup(db):
    from app.storage import storage
    key = "proxies/9.mp4"
    with storage.open_write(key) as fh:
        fh.write(b"x")
    old = utcnow().timestamp() - 3 * config.ORPHAN_MIN_AGE_SECONDS
    os.utime(storage.local_path(key), (old, old))
    clip_key = standalone.place_clip_file(SimpleNamespace(id=9, clip_version=0), SimpleNamespace(proxy_path=key))
    assert storage.local_path(clip_key).stat().st_mtime > utcnow().timestamp() - 60


# --- compose ------------------------------------------------------------------------------------

def test_compose_defines_one_worker_per_job_type():
    text = (ROOT / "compose.yaml").read_text()
    assert 'command: ["python", "-m", "app.worker", "--only", "transcode"]' in text
    assert 'command: ["python", "-m", "app.worker", "--only", "cut"]' in text
    assert "REFCLIPS_WORKER_ROLES: transcode,cut" in text
    assert '"app.health", "worker", "cut"' in text and '"app.health", "worker", "transcode"' in text
    prod = (ROOT / "compose.prod.yaml").read_text()
    assert re.search(r"^  worker-cut:\n    logging: \*logi", prod, re.M)
