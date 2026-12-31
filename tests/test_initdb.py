"""`python -m app.initdb` as the `init` service runs it, also by an older image after a rollback."""
import os
import sqlite3
import subprocess
import sys

from app import config


def _initdb(data_dir):
    env = {**os.environ, "REFCLIPS_DATA_DIR": str(data_dir), "DATABASE_URL": f"sqlite:///{data_dir / 'ref-clips.db'}"}
    return subprocess.run([sys.executable, "-m", "app.initdb"], cwd=config.BASE_DIR, env=env,
                          capture_output=True, text=True, timeout=120)


def _query(data_dir, sql):
    with sqlite3.connect(data_dir / "ref-clips.db") as conn:
        return conn.execute(sql).fetchall()


def test_database_newer_than_the_code_is_left_as_it_is(tmp_path):
    first = _initdb(tmp_path)
    assert first.returncode == 0, first.stderr
    # What a later release leaves behind: its revision id and an additive change.
    _query(tmp_path, "UPDATE alembic_version SET version_num = 'from_a_newer_release'")
    _query(tmp_path, "CREATE TABLE added_later (id INTEGER PRIMARY KEY)")

    again = _initdb(tmp_path)

    assert again.returncode == 0, again.stderr
    assert "from_a_newer_release" in again.stderr and "pomijam migracje" in again.stderr
    assert _query(tmp_path, "SELECT version_num FROM alembic_version") == [("from_a_newer_release",)]
    assert _query(tmp_path, "SELECT count(*) FROM added_later") == [(0,)]


def test_database_older_than_the_code_is_still_upgraded(tmp_path):
    assert _initdb(tmp_path).returncode == 0
    head = _query(tmp_path, "SELECT version_num FROM alembic_version")
    env = {**os.environ, "DATABASE_URL": f"sqlite:///{tmp_path / 'ref-clips.db'}"}
    subprocess.run([sys.executable, "-m", "alembic", "downgrade", "-1"], cwd=config.BASE_DIR, env=env, check=True,
                   capture_output=True, timeout=120)
    assert _query(tmp_path, "SELECT version_num FROM alembic_version") != head

    result = _initdb(tmp_path)

    assert result.returncode == 0, result.stderr
    assert _query(tmp_path, "SELECT version_num FROM alembic_version") == head
