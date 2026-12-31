import logging

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import select

from app import config
from app.db import SessionLocal, engine
from app.models import User
from app.seed import seed

log = logging.getLogger("initdb")


def _unknown_revisions(cfg: Config) -> set[str]:
    """Revisions recorded in the database that this version has no migration file for."""
    with engine.connect() as connection:
        current = MigrationContext.configure(connection).get_current_heads()
    known = {script.revision for script in ScriptDirectory.from_config(cfg).walk_revisions()}
    return set(current) - known


def init_db() -> None:
    cfg = Config(str(config.BASE_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(config.BASE_DIR / "alembic"))
    # After a rollback the database is ahead of the code and upgrade() would fail on the unknown revision. Migrations
    # are additive (docs/ci-cd.md), so the older code runs on the newer schema as it is.
    unknown = _unknown_revisions(cfg)
    if unknown:
        log.warning("Baza ma nowszą rewizję (%s), nieznaną tej wersji aplikacji — pomijam migracje",
                    ", ".join(sorted(unknown)))
    else:
        command.upgrade(cfg, "head")
    with SessionLocal() as db:
        seed(db)


if __name__ == "__main__":
    init_db()
    print("Baza gotowa:", config.DATABASE_URL)
    with SessionLocal() as db:
        if db.scalar(select(User.id).limit(1)) is None:
            print("Brak kont — utwórz administratora: python -m app.create_admin")
