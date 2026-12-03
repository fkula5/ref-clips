"""The result has only names and states, no paths, sizes, versions or exception text, because the
endpoint is public.
"""
from __future__ import annotations

import logging
import sys
from datetime import datetime

from sqlalchemy import select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import config
from app.db import SessionLocal
from app.models import Setting
from app.storage import storage
from app.timeutil import utcnow

log = logging.getLogger("health")

HEARTBEAT_KEY = "worker_heartbeat"  # UTC string in TIME_FORMAT; the key of the single "all" worker
TIME_FORMAT = "%Y-%m-%d %H:%M:%S"
ROLES = ("all", "transcode", "cut")
_RANK = {"ok": 0, "stale": 1, "missing": 2}


def heartbeat_key(role: str = "all") -> str:
    return HEARTBEAT_KEY if role == "all" else f"{HEARTBEAT_KEY}:{role}"


def record_heartbeat(db: Session, now: datetime | None = None, role: str = "all") -> None:
    key = heartbeat_key(role)
    value = (now or utcnow()).strftime(TIME_FORMAT)
    if db.execute(update(Setting).where(Setting.key == key).values(value=value)).rowcount == 0:
        try:
            db.add(Setting(key=key, value=value))
            db.flush()
        except IntegrityError:  # a second worker created the row at the same moment
            db.rollback()
            db.execute(update(Setting).where(Setting.key == key).values(value=value))
    db.commit()


def role_state(db: Session, role: str, now: datetime | None = None) -> str:
    raw = db.scalar(select(Setting.value).where(Setting.key == heartbeat_key(role)))
    if not raw:
        return "missing"
    try:
        beat = datetime.strptime(raw, TIME_FORMAT)
    except ValueError:
        return "stale"
    age = ((now or utcnow()) - beat).total_seconds()
    return "ok" if age <= config.HEALTH_WORKER_STALE_SECONDS else "stale"


def worker_states(db: Session, now: datetime | None = None, roles: tuple[str, ...] | None = None) -> dict[str, str]:
    return {role: role_state(db, role, now) for role in roles or config.WORKER_ROLES}


def worst_state(states) -> str:
    return max(states, key=_RANK.__getitem__, default="missing")


def worker_state(db: Session, now: datetime | None = None) -> str:
    """The worst state among the expected workers (a single install expects just one)."""
    return worst_state(worker_states(db, now).values())


def disk_state() -> str:
    try:
        return "ok" if storage.free_bytes() >= config.HEALTH_DISK_MIN_BYTES else "low"
    except OSError:
        return "error"


def run_checks(now: datetime | None = None) -> dict[str, str]:
    """With several expected workers `worker` is the worst of them and each gets its own `worker_<role>`."""
    roles = config.WORKER_ROLES
    split = {f"worker_{role}": "unknown" for role in roles} if len(roles) > 1 else {}
    checks = {"db": "ok", "worker": "unknown", **split, "disk": disk_state()}
    try:
        with SessionLocal() as db:
            db.execute(text("SELECT 1"))
            states = worker_states(db, now)
        checks["worker"] = worst_state(states.values())
        if split:
            checks.update({f"worker_{role}": state for role, state in states.items()})
    except Exception:  # noqa: BLE001 - details go to the log, not the response
        log.warning("Sprawdzenie bazy nie powiodło się", exc_info=True)
        checks["db"] = "error"
    return checks


def is_healthy(checks: dict[str, str]) -> bool:
    return all(state == "ok" for state in checks.values())


def main(argv: list[str]) -> int:
    """`worker` checks every expected worker, `worker <role>` just that one (the container healthchecks)."""
    if argv[1:2] != ["worker"] or len(argv) > 3 or (len(argv) == 3 and argv[2] not in ROLES):
        print("Użycie: python -m app.health worker [all|transcode|cut]", file=sys.stderr)
        return 2
    try:
        with SessionLocal() as db:
            states = worker_states(db, roles=(argv[2],) if len(argv) == 3 else None)
    except Exception:  # noqa: BLE001
        return 1
    return 0 if worst_state(states.values()) == "ok" else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
