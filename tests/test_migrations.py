import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlalchemy import create_engine, event, inspect
from sqlalchemy.engine import Engine

from app import config
from app.db import Base

EXPECTED_TABLES = {
    "users", "user_roles", "sessions", "invites", "login_attempts", "matches", "match_officials",
    "videos", "upload_sessions", "period_marks", "categories", "clips", "ratings", "comments",
    "jobs", "settings", "upload_rejections", "share_links", "share_link_clips",
    "sheet_elements", "sheets", "sheet_columns", "sheet_rows", "sheet_cells", "notifications",
    "training_groups", "group_members", "training_sets", "training_set_clips", "training_set_groups",
    "match_scoresheets", "email_preferences", "self_assessments", "self_assessment_clips", "leagues",
    "password_reset_requests", "audit_events", "tags", "clip_tags",
    "workspaces", "workspace_members", "workspace_member_roles", "workspace_invites", "workspace_registrations",
}


def _config(url):
    cfg = Config(str(config.BASE_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(config.BASE_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", url)
    return cfg


def test_migrations_match_models(tmp_path):
    url = f"sqlite:///{tmp_path / 'm.db'}"
    command.upgrade(_config(url), "head")
    engine = create_engine(url)
    assert EXPECTED_TABLES <= set(inspect(engine).get_table_names())
    with engine.connect() as conn:
        diff = compare_metadata(MigrationContext.configure(conn), Base.metadata)
    assert diff == []


def test_migration_downgrade_and_seed(tmp_path):
    from sqlalchemy.orm import Session

    from app.models import Category, Setting
    from app.seed import seed

    url = f"sqlite:///{tmp_path / 'm.db'}"
    cfg = _config(url)
    command.upgrade(cfg, "head")
    engine = create_engine(url)
    with Session(engine) as db:
        seed(db)
        seed(db)
        assert db.get(Setting, "retention_days").value == "30"
        names = [c.name for c in db.query(Category).order_by(Category.sort)]
        assert len(names) == len(set(names))
    command.downgrade(cfg, "base")
    assert not (EXPECTED_TABLES & set(inspect(create_engine(url)).get_table_names()))


def test_notes_column_migration_keeps_existing_uploads(tmp_path):
    from sqlalchemy import text

    url = f"sqlite:///{tmp_path / 'm.db'}"
    cfg = _config(url)
    command.upgrade(cfg, "mvp0001")
    engine = create_engine(url)
    assert "notes" not in {c["name"] for c in inspect(engine).get_columns("upload_sessions")}
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO users (id, email, name, is_active) VALUES (1, 'a@b.pl', 'A', 1)"))
        conn.execute(text(
            "INSERT INTO upload_sessions (id, user_id, filename, size_bytes, offset_bytes, reserved_bytes, "
            "metadata_json) VALUES ('abc', 1, 'mecz.mp4', 10, 5, 0, '{}')"))
    command.upgrade(cfg, "head")
    with engine.connect() as conn:
        row = conn.execute(text("SELECT id, offset_bytes, notes FROM upload_sessions")).one()
        assert tuple(row) == ("abc", 5, "")
        assert compare_metadata(MigrationContext.configure(conn), Base.metadata) == []
    command.downgrade(cfg, "mvp0001")
    assert "notes" not in {c["name"] for c in inspect(create_engine(url)).get_columns("upload_sessions")}


def test_comment_indexes_migration_is_additive(tmp_path):
    from sqlalchemy import text

    url = f"sqlite:///{tmp_path / 'm.db'}"
    cfg = _config(url)
    command.upgrade(cfg, "mvp0002")
    engine = create_engine(url)
    assert not {"ix_comments_clip_id", "ix_comments_match_id"} & {i["name"] for i in inspect(engine).get_indexes("comments")}
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO users (id, email, name, is_active) VALUES (1, 'a@b.pl', 'A', 1)"))
        conn.execute(text("INSERT INTO matches (id, date, level, team_a_name, team_a_color, team_b_name, team_b_color) "
            "VALUES (1, '2026-10-28', '', '', '', '', '')"))
        conn.execute(text("INSERT INTO comments (match_id, author_id, body) VALUES (1, 1, 'Zostaje')"))
    command.upgrade(cfg, "head")
    assert {"ix_comments_clip_id", "ix_comments_match_id"} <= {i["name"] for i in inspect(engine).get_indexes("comments")}
    with engine.connect() as conn:
        assert conn.execute(text("SELECT body FROM comments")).scalar() == "Zostaje"
        assert compare_metadata(MigrationContext.configure(conn), Base.metadata) == []
    command.downgrade(cfg, "mvp0002")
    assert "ix_comments_clip_id" not in {i["name"] for i in inspect(create_engine(url)).get_indexes("comments")}


def test_retention_migration_is_additive(tmp_path):
    from sqlalchemy import text

    url = f"sqlite:///{tmp_path / 'm.db'}"
    cfg = _config(url)
    command.upgrade(cfg, "mvp0003")
    engine = create_engine(url)
    assert "proxy_bytes" not in {c["name"] for c in inspect(engine).get_columns("videos")}
    assert "upload_rejections" not in inspect(engine).get_table_names()
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO users (id, email, name, is_active) VALUES (1, 'a@b.pl', 'A', 1)"))
        conn.execute(text("INSERT INTO matches (id, date, level, team_a_name, team_a_color, team_b_name, team_b_color) "
            "VALUES (1, '2026-10-28', '', '', '', '', '')"))
        conn.execute(text("INSERT INTO videos (id, match_id, size_bytes, content, status, label, original_filename) "
                          "VALUES (1, 1, 123, 'full', 'ready', 'Całość', 'm.mp4')"))
    command.upgrade(cfg, "head")
    with engine.begin() as conn:
        assert tuple(conn.execute(text("SELECT size_bytes, proxy_bytes, label FROM videos")).one()) == (123, None, "Całość")
        conn.execute(text("INSERT INTO upload_rejections (created_at, user_id, filename, size_bytes, free_bytes) "
                          "VALUES ('2026-11-02 10:00:00', 1, 'a.mp4', 10, 5)"))
        assert conn.execute(text("SELECT filename FROM upload_rejections")).scalar() == "a.mp4"
        assert compare_metadata(MigrationContext.configure(conn), Base.metadata) == []
    command.downgrade(cfg, "mvp0003")
    assert "upload_rejections" not in inspect(create_engine(url)).get_table_names()
    assert "proxy_bytes" not in {c["name"] for c in inspect(create_engine(url)).get_columns("videos")}


def test_share_links_migration_is_additive(tmp_path):
    from sqlalchemy import text

    url = f"sqlite:///{tmp_path / 'm.db'}"
    cfg = _config(url)
    command.upgrade(cfg, "mvp0004")
    engine = create_engine(url)
    assert "share_links" not in inspect(engine).get_table_names()
    command.upgrade(cfg, "head")
    with engine.begin() as conn:
        conn.execute(text("PRAGMA foreign_keys=ON"))
        conn.execute(text("INSERT INTO users (id, email, name, is_active) VALUES (1, 'a@b.pl', 'A', 1)"))
        conn.execute(text("INSERT INTO matches (id, date, level, team_a_name, team_a_color, team_b_name, team_b_color) "
                          "VALUES (1, '2026-10-28', '', '', '', '', '')"))
        conn.execute(text("INSERT INTO videos (id, match_id, size_bytes, content, status, label, original_filename) "
                          "VALUES (1, 1, 1, 'full', 'ready', '', '')"))
        for i in (1, 2):
            conn.execute(text("INSERT INTO clips (id, match_id, video_id, whole_team, time_sec, margin_before, margin_after, "
                              "description, status, clip_version) VALUES (:i, 1, 1, 0, 10, 15, 15, '', 'cut', 1)"), {"i": i})
        conn.execute(text("INSERT INTO share_links (id, token_hash, created_by, expires_at) VALUES (1, 'h', 1, '2026-12-01')"))
        conn.execute(text("INSERT INTO share_link_clips VALUES (1, 1, 1), (1, 2, 2)"))
        assert conn.execute(text("SELECT view_count FROM share_links")).scalar() == 0
        conn.execute(text("DELETE FROM clips WHERE id = 2"))
        assert conn.execute(text("SELECT clip_id FROM share_link_clips")).scalars().all() == [1]
        conn.execute(text("DELETE FROM users WHERE id = 1"))
        assert conn.execute(text("SELECT created_by FROM share_links")).one()[0] is None
        conn.execute(text("DELETE FROM share_links"))
        assert conn.execute(text("SELECT count(*) FROM share_link_clips")).scalar() == 0
        assert conn.execute(text("SELECT count(*) FROM clips")).scalar() == 1
        assert compare_metadata(MigrationContext.configure(conn), Base.metadata) == []
    command.downgrade(cfg, "mvp0004")
    assert not {"share_links", "share_link_clips"} & set(inspect(create_engine(url)).get_table_names())


def test_sheet_migration_seeds_elements_and_cascades(tmp_path):
    from sqlalchemy import text

    url = f"sqlite:///{tmp_path / 'm.db'}"
    cfg = _config(url)
    command.upgrade(cfg, "mvp0005")
    assert "sheets" not in inspect(create_engine(url)).get_table_names()
    command.upgrade(cfg, "head")
    engine = create_engine(url)
    with engine.begin() as conn:
        conn.execute(text("PRAGMA foreign_keys=ON"))
        names = conn.execute(text("SELECT name FROM sheet_elements WHERE is_active ORDER BY sort")).scalars().all()
        assert names[:3] == ["Obowiązki przedmeczowe", "Przygotowanie fizyczne", "Mechanika"]
        assert names[-1] == "Jakość pracy" and len(names) == 10
        conn.execute(text("INSERT INTO users (id, email, name, is_active) VALUES (1, 'a@b.pl', 'A', 1)"))
        conn.execute(text("INSERT INTO matches (id, date, level, team_a_name, team_a_color, team_b_name, team_b_color) "
                          "VALUES (1, '2026-10-28', '', '', '', '', '')"))
        conn.execute(text("INSERT INTO sheets (id, match_id, coach_id) VALUES (1, 1, 1)"))
        conn.execute(text("INSERT INTO sheet_columns (id, sheet_id, position, function, official_name) VALUES (1, 1, 0, 'CC', 'X')"))
        conn.execute(text("INSERT INTO sheet_rows (id, sheet_id, position, name) VALUES (1, 1, 0, 'Mechanika')"))
        conn.execute(text("INSERT INTO sheet_cells (row_id, column_id, text) VALUES (1, 1, 'ok')"))
        assert compare_metadata(MigrationContext.configure(conn), Base.metadata) == []
    for sql in ("INSERT INTO sheets (match_id, coach_id) VALUES (1, 1)",  # second sheet
                "UPDATE sheets SET status = 'published'",  # no difficulty
                "UPDATE sheets SET difficulty = 'bardzo'",
                "DELETE FROM users WHERE id = 1"):  # author FK: no cascade
        with engine.begin() as conn, pytest.raises(Exception):
            conn.execute(text("PRAGMA foreign_keys=ON"))
            conn.execute(text(sql))
    with engine.begin() as conn:
        conn.execute(text("PRAGMA foreign_keys=ON"))
        conn.execute(text("DELETE FROM matches WHERE id = 1"))
        for table in ("sheets", "sheet_columns", "sheet_rows", "sheet_cells"):
            assert conn.execute(text(f"SELECT count(*) FROM {table}")).scalar() == 0, table
        assert conn.execute(text("SELECT count(*) FROM sheet_elements")).scalar() == 10
    command.downgrade(cfg, "mvp0005")
    assert not {"sheets", "sheet_elements", "sheet_cells"} & set(inspect(create_engine(url)).get_table_names())


def test_notifications_migration_is_additive_and_cascades(tmp_path):
    from sqlalchemy import text

    url = f"sqlite:///{tmp_path / 'm.db'}"
    cfg = _config(url)
    command.upgrade(cfg, "mvp0006")
    assert "notifications" not in inspect(create_engine(url)).get_table_names()
    command.upgrade(cfg, "head")
    engine = create_engine(url)
    assert {"ix_notifications_unread", "ix_notifications_clip_id"} <= {i["name"] for i in inspect(engine).get_indexes("notifications")}
    with engine.begin() as conn:
        conn.execute(text("PRAGMA foreign_keys=ON"))
        for i in (1, 2):
            conn.execute(text(f"INSERT INTO users (id, email, name, is_active) VALUES ({i}, 'u{i}@b.pl', 'U', 1)"))
        conn.execute(text("INSERT INTO matches (id, date, level, team_a_name, team_a_color, team_b_name, team_b_color) "
                          "VALUES (1, '2026-10-28', '', '', '', '', '')"))
        conn.execute(text("INSERT INTO videos (id, match_id, size_bytes, content, status, label, original_filename) "
                          "VALUES (1, 1, 1, 'full', 'ready', '', '')"))
        conn.execute(text("INSERT INTO clips (id, match_id, video_id, whole_team, time_sec, margin_before, margin_after, "
                          "description, status, clip_version) VALUES (1, 1, 1, 0, 10, 15, 15, '', 'cut', 1)"))
        conn.execute(text("INSERT INTO notifications (recipient_id, kind, actor_id, match_id, clip_id, verdict) "
                          "VALUES (1, 'rating', 2, 1, 1, 'correct'), (1, 'match_comment', 2, 1, NULL, NULL)"))
        assert conn.execute(text("SELECT count(*) FROM notifications WHERE read_at IS NULL")).scalar() == 2
        assert compare_metadata(MigrationContext.configure(conn), Base.metadata) == []
    for sql in ("INSERT INTO notifications (recipient_id, kind, match_id) VALUES (1, 'bogus', 1)",
                "INSERT INTO notifications (recipient_id, kind, match_id, verdict) VALUES (1, 'rating', 1, 'bogus')"):
        with engine.begin() as conn, pytest.raises(Exception):
            conn.execute(text("PRAGMA foreign_keys=ON"))
            conn.execute(text(sql))
    with engine.begin() as conn:
        conn.execute(text("PRAGMA foreign_keys=ON"))
        conn.execute(text("DELETE FROM users WHERE id = 2"))
        assert conn.execute(text("SELECT count(*) FROM notifications WHERE actor_id IS NULL")).scalar() == 2
        conn.execute(text("DELETE FROM clips"))
        assert conn.execute(text("SELECT kind FROM notifications")).scalars().all() == ["match_comment"]
        conn.execute(text("DELETE FROM users WHERE id = 1"))
        assert conn.execute(text("SELECT count(*) FROM notifications")).scalar() == 0
    command.downgrade(cfg, "mvp0006")
    assert "notifications" not in inspect(create_engine(url)).get_table_names()


def test_groups_migration_keeps_notifications_and_cascades_memberships(tmp_path):
    from sqlalchemy import text

    url = f"sqlite:///{tmp_path / 'm.db'}"
    cfg = _config(url)
    command.upgrade(cfg, "mvp0007")
    engine = create_engine(url)
    with engine.begin() as conn:
        for i in (1, 2):
            conn.execute(text(f"INSERT INTO users (id, email, name, is_active) VALUES ({i}, 'u{i}@b.pl', 'U', 1)"))
        conn.execute(text("INSERT INTO matches (id, date, level, team_a_name, team_a_color, team_b_name, team_b_color) "
                          "VALUES (1, '2026-10-28', '', '', '', '', '')"))
        conn.execute(text("INSERT INTO notifications (recipient_id, kind, actor_id, match_id) VALUES (1, 'match_comment', 2, 1)"))
        conn.execute(text("INSERT INTO videos (id, match_id, label, original_filename, size_bytes, content, status) VALUES (1, 1, '', 'a.mp4', 0, 'full', 'ready')"))
        conn.execute(text("INSERT INTO clips (id, match_id, video_id, author_id, whole_team, time_sec, margin_before, "
                          "margin_after, description, described_at, status, clip_version) "
                          "VALUES (1, 1, 1, 1, 0, 5, 15, 15, '', '2026-10-29 12:00:00', 'new', 0)"))
    command.upgrade(cfg, "head")
    assert {"training_groups", "group_members"} <= set(inspect(engine).get_table_names())
    assert "ix_group_members_user_id" in {i["name"] for i in inspect(engine).get_indexes("group_members")}
    assert "ix_clips_described_by_id" in {i["name"] for i in inspect(engine).get_indexes("clips")}
    with engine.begin() as conn:
        conn.execute(text("PRAGMA foreign_keys=ON"))
        assert conn.execute(text("SELECT described_by_id FROM clips")).scalar() is None
        conn.execute(text("INSERT INTO users (id, email, name, is_active) VALUES (3, 'u3@b.pl', 'U', 1)"))
        conn.execute(text("UPDATE clips SET described_by_id = 3"))
        assert conn.execute(text("SELECT kind, match_id, group_id FROM notifications")).one() == ("match_comment", 1, None)
        conn.execute(text("INSERT INTO training_groups (id, name) VALUES (1, 'A')"))
        conn.execute(text("INSERT INTO group_members (group_id, user_id, role) VALUES (1, 1, 'coach'), (1, 2, 'referee')"))
        conn.execute(text("INSERT INTO notifications (recipient_id, kind, actor_id, group_id) VALUES (2, 'group_added', 1, 1)"))
        assert compare_metadata(MigrationContext.configure(conn), Base.metadata) == []
    for sql in ("INSERT INTO group_members (group_id, user_id, role) VALUES (1, 1, 'referee')",  # once per account
                "INSERT INTO group_members (group_id, user_id, role) VALUES (1, 2, 'boss')",
                "INSERT INTO notifications (recipient_id, kind) VALUES (1, 'bogus')"):
        with engine.begin() as conn, pytest.raises(Exception):
            conn.execute(text("PRAGMA foreign_keys=ON"))
            conn.execute(text(sql))
    with engine.begin() as conn:
        conn.execute(text("PRAGMA foreign_keys=ON"))
        conn.execute(text("DELETE FROM training_groups"))
        assert conn.execute(text("SELECT count(*) FROM group_members")).scalar() == 0
        assert conn.execute(text("SELECT kind FROM notifications")).scalars().all() == ["match_comment"]
        conn.execute(text("DELETE FROM users WHERE id = 3"))
        assert conn.execute(text("SELECT described_by_id FROM clips")).scalar() is None
        conn.execute(text("INSERT INTO training_groups (id, name) VALUES (2, 'B')"))
        conn.execute(text("INSERT INTO notifications (recipient_id, kind, group_id) VALUES (2, 'group_added', 2)"))
    command.downgrade(cfg, "mvp0007")
    tables = set(inspect(create_engine(url)).get_table_names())
    assert not {"training_groups", "group_members"} & tables
    with create_engine(url).connect() as conn:
        assert conn.execute(text("SELECT kind FROM notifications")).scalars().all() == ["match_comment"]
        assert "group_id" not in {c["name"] for c in inspect(conn).get_columns("notifications")}
        assert "described_by_id" not in {c["name"] for c in inspect(conn).get_columns("clips")}


def test_training_sets_migration_is_additive_and_cascades(tmp_path):
    from sqlalchemy import text

    url = f"sqlite:///{tmp_path / 'm.db'}"
    cfg = _config(url)
    command.upgrade(cfg, "mvp0008")
    engine = create_engine(url)
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO users (id, email, name, is_active) VALUES (1, 'a@b.pl', 'A', 1)"))
        conn.execute(text("INSERT INTO matches (id, date, level, team_a_name, team_a_color, team_b_name, team_b_color) "
                          "VALUES (1, '2026-10-28', '', '', '', '', '')"))
        conn.execute(text("INSERT INTO videos (id, match_id, size_bytes, content, status, label, original_filename) "
                          "VALUES (1, 1, 1, 'full', 'ready', '', '')"))
        for i in (1, 2):
            conn.execute(text("INSERT INTO clips (id, match_id, video_id, whole_team, time_sec, margin_before, margin_after, "
                              "description, status, clip_version) VALUES (:i, 1, 1, 0, 10, 15, 15, 'Opis', 'cut', 1)"), {"i": i})
        conn.execute(text("INSERT INTO training_groups (id, name) VALUES (1, 'G')"))
    assert not {"training_sets", "training_set_clips", "training_set_groups"} & set(inspect(engine).get_table_names())
    command.upgrade(cfg, "head")
    assert "ix_training_set_clips_clip_id" in {i["name"] for i in inspect(create_engine(url)).get_indexes("training_set_clips")}
    with engine.begin() as conn:
        conn.execute(text("PRAGMA foreign_keys=ON"))
        assert conn.execute(text("SELECT description FROM clips WHERE id = 1")).scalar() == "Opis"  # old tables untouched
        conn.execute(text("INSERT INTO training_sets (id, name, created_by) VALUES (1, 'Zestaw', 1)"))
        assert tuple(conn.execute(text("SELECT description, show_names FROM training_sets")).one()) == ("", 0)
        conn.execute(text("INSERT INTO training_set_clips (set_id, clip_id, position) VALUES (1, 1, 1), (1, 2, 2)"))
        conn.execute(text("INSERT INTO training_set_groups (set_id, group_id) VALUES (1, 1)"))
        assert conn.execute(text("SELECT note FROM training_set_clips WHERE clip_id = 1")).scalar() == ""
        assert compare_metadata(MigrationContext.configure(conn), Base.metadata) == []
    with engine.begin() as conn, pytest.raises(Exception):  # a clip is in a set at most once
        conn.execute(text("PRAGMA foreign_keys=ON"))
        conn.execute(text("INSERT INTO training_set_clips (set_id, clip_id, position) VALUES (1, 1, 3)"))
    with engine.begin() as conn:
        conn.execute(text("PRAGMA foreign_keys=ON"))
        conn.execute(text("DELETE FROM clips WHERE id = 2"))
        assert conn.execute(text("SELECT clip_id FROM training_set_clips")).scalars().all() == [1]
        conn.execute(text("DELETE FROM matches"))  # takes its clips along
        assert conn.execute(text("SELECT count(*) FROM training_set_clips")).scalar() == 0
        assert conn.execute(text("SELECT count(*) FROM training_sets")).scalar() == 1
        conn.execute(text("DELETE FROM training_groups"))
        assert conn.execute(text("SELECT count(*) FROM training_set_groups")).scalar() == 0
        conn.execute(text("DELETE FROM users"))
        assert conn.execute(text("SELECT created_by FROM training_sets")).scalar() is None
    command.downgrade(cfg, "mvp0008")
    assert not {"training_sets", "training_set_clips", "training_set_groups"} & set(inspect(create_engine(url)).get_table_names())
    assert {"training_groups", "clips"} <= set(inspect(create_engine(url)).get_table_names())


def test_scoresheets_migration_is_additive_and_cascades(tmp_path):
    from sqlalchemy import text

    url = f"sqlite:///{tmp_path / 'm.db'}"
    cfg = _config(url)
    command.upgrade(cfg, "mvp0009")
    engine = create_engine(url)
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO users (id, email, name, is_active) VALUES (1, 'a@b.pl', 'A', 1)"))
        conn.execute(text("INSERT INTO matches (id, date, level, team_a_name, team_a_color, team_b_name, team_b_color) "
                          "VALUES (1, '2026-10-28', '', '', '', '', '')"))
    assert "match_scoresheets" not in inspect(engine).get_table_names()
    command.upgrade(cfg, "head")
    assert "ix_match_scoresheets_match_id" in {i["name"] for i in inspect(create_engine(url)).get_indexes("match_scoresheets")}
    with engine.begin() as conn:
        conn.execute(text("PRAGMA foreign_keys=ON"))
        assert conn.execute(text("SELECT count(*) FROM matches")).scalar() == 1  # old tables untouched
        conn.execute(text("INSERT INTO match_scoresheets (match_id, path, original_filename, content_type, size_bytes, uploaded_by) "
                          "VALUES (1, 'scoresheets/x.pdf', 'p.pdf', 'application/pdf', 10, 1)"))
        assert conn.execute(text("SELECT created_at FROM match_scoresheets")).scalar() is not None
        assert compare_metadata(MigrationContext.configure(conn), Base.metadata) == []
    with engine.begin() as conn:
        conn.execute(text("PRAGMA foreign_keys=ON"))
        conn.execute(text("DELETE FROM users"))
        assert conn.execute(text("SELECT uploaded_by FROM match_scoresheets")).scalar() is None
        conn.execute(text("DELETE FROM matches"))
        assert conn.execute(text("SELECT count(*) FROM match_scoresheets")).scalar() == 0
    command.downgrade(cfg, "mvp0009")
    assert "match_scoresheets" not in set(inspect(create_engine(url)).get_table_names())
    assert {"training_sets", "matches"} <= set(inspect(create_engine(url)).get_table_names())


def test_email_digest_migration_is_additive_and_cascades(tmp_path):
    from sqlalchemy import text

    url = f"sqlite:///{tmp_path / 'm.db'}"
    cfg = _config(url)
    command.upgrade(cfg, "mvp0010")
    engine = create_engine(url)
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO users (id, email, name, is_active) VALUES (1, 'a@b.pl', 'A', 1), "
                          "(2, 'c@d.pl', 'C', 1)"))
    assert "email_preferences" not in inspect(engine).get_table_names()
    command.upgrade(cfg, "head")
    assert {"email_preferences"} <= set(inspect(create_engine(url)).get_table_names())
    with engine.begin() as conn:
        conn.execute(text("PRAGMA foreign_keys=ON"))
        assert conn.execute(text("SELECT count(*) FROM users")).scalar() == 2  # existing accounts untouched
        assert conn.execute(text("SELECT count(*) FROM email_preferences")).scalar() == 0  # no row means the defaults
        conn.execute(text("INSERT INTO email_preferences (user_id, unsubscribe_token) VALUES (1, 'tok'), (2, NULL)"))
        row = conn.execute(text("SELECT digest_enabled, new_clips_in_groups, group_added, last_digest_until "
                                "FROM email_preferences WHERE user_id = 1")).one()
        assert tuple(row) == (1, None, None, None)  # on by default, every event follows the roles
        assert compare_metadata(MigrationContext.configure(conn), Base.metadata) == []
    with engine.begin() as conn, pytest.raises(Exception):  # a token identifies one account
        conn.execute(text("PRAGMA foreign_keys=ON"))
        conn.execute(text("INSERT INTO email_preferences (user_id, unsubscribe_token) VALUES (3, 'tok')"))
    with engine.begin() as conn:
        conn.execute(text("PRAGMA foreign_keys=ON"))
        conn.execute(text("DELETE FROM users WHERE id = 1"))
        assert conn.execute(text("SELECT user_id FROM email_preferences")).scalars().all() == [2]
    command.downgrade(cfg, "mvp0010")
    tables = set(inspect(create_engine(url)).get_table_names())
    assert "email_preferences" not in tables and {"users", "match_scoresheets"} <= tables
    command.upgrade(cfg, "head")
    assert "email_preferences" in set(inspect(create_engine(url)).get_table_names())


def test_standalone_self_assessment_migration_keeps_data_and_downgrade_drops_standalone_sheets(tmp_path):
    from sqlalchemy import text

    url = f"sqlite:///{tmp_path / 'm.db'}"
    cfg = _config(url)
    command.upgrade(cfg, "mvp0012")
    engine = create_engine(url)
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO users (id, email, name, is_active) VALUES (1, 'a@b.pl', 'A', 1)"))
        conn.execute(text("INSERT INTO matches (id, date, level, team_a_name, team_a_color, team_b_name, team_b_color) "
                          "VALUES (1, '2026-10-28', '', '', '', '', '')"))
        conn.execute(text("INSERT INTO self_assessments (id, match_id, user_id, opinion) VALUES (1, 1, 1, 'Zostaje')"))
        conn.execute(text("INSERT INTO self_assessment_clips (self_assessment_id, position, description) "
                          "VALUES (1, 0, 'wiersz')"))
        conn.execute(text("INSERT INTO notifications (recipient_id, kind, match_id, self_assessment_id) "
                          "VALUES (1, 'self_assessment', 1, 1)"))
    command.upgrade(cfg, "head")
    with engine.begin() as conn:
        assert conn.execute(text("SELECT opinion, league, match_date FROM self_assessments")).one() == ("Zostaje", "", None)
        assert conn.execute(text("SELECT is_manual FROM self_assessment_clips")).scalar() == 0
        assert conn.execute(text("SELECT COUNT(*) FROM notifications")).scalar() == 1
        # several standalone sheets of one user are allowed (NULLs are distinct in a unique constraint)
        for i in (2, 3):
            conn.execute(text("INSERT INTO self_assessments (id, match_id, user_id, league) VALUES (:i, NULL, 1, 'L')"),
                         {"i": i})
        conn.execute(text("INSERT INTO self_assessment_clips (self_assessment_id, position, is_manual) VALUES (2, 0, 1)"))
        conn.execute(text("INSERT INTO notifications (recipient_id, kind, self_assessment_id) "
                          "VALUES (1, 'self_assessment', 2)"))
    with engine.connect() as conn:
        assert compare_metadata(MigrationContext.configure(conn), Base.metadata) == []
    command.downgrade(cfg, "mvp0012")
    with engine.connect() as conn:
        assert conn.execute(text("SELECT id FROM self_assessments")).scalars().all() == [1]
        assert conn.execute(text("SELECT COUNT(*) FROM self_assessment_clips")).scalar() == 1
        assert conn.execute(text("SELECT self_assessment_id FROM notifications")).scalars().all() == [1]


def test_leagues_migration_seeds_from_match_levels_collapses_spellings_and_downgrades(tmp_path):
    from sqlalchemy import text

    url = f"sqlite:///{tmp_path / 'm.db'}"
    cfg = _config(url)
    command.upgrade(cfg, "mvp0013")
    engine = create_engine(url)
    levels = ["II liga"] * 3 + ["II Liga", "  ii  liga "] + ["2 liga"] * 2 + [" III liga ", "", "   ", ""] \
        + ["Żaki"] + ["zaki"] * 2 + ["A liga", "a LIGA"]  # a tie: the alphabetically first spelling wins
    with engine.begin() as conn:
        for index, level in enumerate(levels, start=1):
            conn.execute(text("INSERT INTO matches (id, date, level, team_a_name, team_a_color, team_b_name, "
                              "team_b_color) VALUES (:i, '2026-10-28', :level, '', '', '', '')"),
                         {"i": index, "level": level})
    assert "leagues" not in inspect(engine).get_table_names()
    command.upgrade(cfg, "head")
    with engine.connect() as conn:
        rows = conn.execute(text("SELECT name, position, is_active FROM leagues ORDER BY position")).all()
        assert [tuple(r) for r in rows] == [("2 liga", 10, 1), ("A liga", 20, 1), ("II liga", 30, 1),
                                            ("III liga", 40, 1), ("zaki", 50, 1)]
        assert conn.execute(text("SELECT created_at FROM leagues LIMIT 1")).scalar() is not None
        # other spellings of a league are rewritten to its name; empty levels stay empty
        unified = ["II liga"] * 5 + ["2 liga"] * 2 + ["III liga", "", "   ", ""] + ["zaki"] * 3 + ["A liga"] * 2
        assert sorted(conn.execute(text("SELECT level FROM matches")).scalars().all()) == sorted(unified)
        assert compare_metadata(MigrationContext.configure(conn), Base.metadata) == []
    command.downgrade(cfg, "mvp0013")
    assert "leagues" not in inspect(create_engine(url)).get_table_names()
    with engine.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM matches")).scalar() == len(levels)
    command.upgrade(cfg, "head")
    assert "leagues" in inspect(create_engine(url)).get_table_names()


def test_leagues_migration_on_an_empty_database_seeds_nothing(tmp_path):
    from sqlalchemy import text

    url = f"sqlite:///{tmp_path / 'm.db'}"
    command.upgrade(_config(url), "head")
    with create_engine(url).connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM leagues")).scalar() == 0


def test_password_reset_requests_migration_creates_the_table_with_indexes_and_downgrades(tmp_path):
    from sqlalchemy import text

    url = f"sqlite:///{tmp_path / 'm.db'}"
    cfg = _config(url)
    command.upgrade(cfg, "mvp0014")
    engine = create_engine(url)
    assert "password_reset_requests" not in inspect(engine).get_table_names()
    command.upgrade(cfg, "head")
    inspector = inspect(create_engine(url))
    assert {c["name"] for c in inspector.get_columns("password_reset_requests")} == {
        "id", "kind", "email_key", "ip", "mailed", "requested_at", "invite_id"}
    assert {tuple(i["column_names"]) for i in inspector.get_indexes("password_reset_requests")} == {
        ("email_key",), ("ip",), ("requested_at",)}
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO password_reset_requests (kind, email_key, ip, mailed, requested_at) "
                          "VALUES ('reset', 'abc', '1.2.3.4', 1, '2026-11-27 10:00:00')"))
    with engine.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM password_reset_requests")).scalar() == 1
        assert compare_metadata(MigrationContext.configure(conn), Base.metadata) == []
    command.downgrade(cfg, "mvp0014")
    assert "password_reset_requests" not in inspect(create_engine(url)).get_table_names()
    command.upgrade(cfg, "head")
    assert "password_reset_requests" in inspect(create_engine(url)).get_table_names()


def test_recording_share_link_migration_cascades_and_downgrade_drops_those_links(tmp_path):
    from sqlalchemy import text

    url = f"sqlite:///{tmp_path / 'm.db'}"
    cfg = _config(url)
    command.upgrade(cfg, "mvp0016")
    engine = create_engine(url)
    assert "video_id" not in {c["name"] for c in inspect(engine).get_columns("share_links")}
    command.upgrade(cfg, "head")
    new_video = ("INSERT INTO videos (id, match_id, label, original_filename, size_bytes, content, status, created_at) "
             "VALUES ({}, 1, '', '', 0, 'full', 'ready', CURRENT_TIMESTAMP)")
    insert = ("INSERT INTO share_links (id, token_hash, expires_at, video_id) VALUES "
              "({}, '{}', '2030-01-01', {})")
    with engine.begin() as conn:
        conn.exec_driver_sql("PRAGMA foreign_keys=ON")
        conn.execute(text("INSERT INTO matches (id, date, level, team_a_name, team_a_color, team_b_name, team_b_color) "
            "VALUES (1, '2026-10-28', '', '', '', '', '')"))
        conn.execute(text(new_video.format(1)))
        conn.execute(text(insert.format(1, "a", 1)))
        conn.execute(text(insert.format(2, "b", "NULL")))
        conn.execute(text("DELETE FROM videos"))
        assert conn.execute(text("SELECT id FROM share_links")).scalars().all() == [2]
        conn.execute(text(new_video.format(2)))
        conn.execute(text(insert.format(3, "c", 2)))
    command.downgrade(cfg, "mvp0016")
    inspector = inspect(create_engine(url))
    assert "video_id" not in {c["name"] for c in inspector.get_columns("share_links")}
    with create_engine(url).connect() as conn:
        assert conn.execute(text("SELECT id FROM share_links")).scalars().all() == [2]
    command.upgrade(cfg, "head")
    with create_engine(url).connect() as conn:
        assert compare_metadata(MigrationContext.configure(conn), Base.metadata) == []


def test_tags_migration_is_additive_and_cascades_both_ways(tmp_path):
    from sqlalchemy import text

    url = f"sqlite:///{tmp_path / 'm.db'}"
    cfg = _config(url)
    command.upgrade(cfg, "mvp0017")
    engine = create_engine(url)
    assert not {"tags", "clip_tags"} & set(inspect(engine).get_table_names())
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO matches (id, date, level, team_a_name, team_a_color, team_b_name, team_b_color) "
                          "VALUES (1, '2026-10-28', '', '', '', '', '')"))
        conn.execute(text("INSERT INTO videos (id, match_id, size_bytes, content, status, label, original_filename) "
                          "VALUES (1, 1, 1, 'full', 'ready', '', '')"))
        conn.execute(text("INSERT INTO clips (id, match_id, video_id, whole_team, time_sec, margin_before, margin_after, "
                          "description, status, clip_version) VALUES (1, 1, 1, 0, 10, 15, 15, 'Zostaje', 'cut', 1)"))
    command.upgrade(cfg, "head")
    assert {"ix_clip_tags_tag_id"} <= {i["name"] for i in inspect(create_engine(url)).get_indexes("clip_tags")}
    with engine.begin() as conn:
        conn.execute(text("PRAGMA foreign_keys=ON"))
        assert conn.execute(text("SELECT description FROM clips")).scalar() == "Zostaje"
        conn.execute(text("INSERT INTO tags (id, code, name, position) VALUES (1, 'DW', 'Double whistle', 10), "
                          "(2, 'HD', 'Help defender', 20)"))
        assert conn.execute(text("SELECT description FROM tags WHERE id = 1")).scalar() == ""
        conn.execute(text("INSERT INTO clip_tags VALUES (1, 1), (1, 2)"))
        assert compare_metadata(MigrationContext.configure(conn), Base.metadata) == []
    for sql in ("INSERT INTO clip_tags VALUES (1, 1)",  # the pair is unique
                "INSERT INTO tags (code, name, position) VALUES ('DW', 'Drugi', 30)",
                "INSERT INTO clip_tags VALUES (1, 99)",  # unknown tag
                "INSERT INTO clip_tags VALUES (99, 1)"):  # unknown clip
        with engine.begin() as conn, pytest.raises(Exception):
            conn.execute(text("PRAGMA foreign_keys=ON"))
            conn.execute(text(sql))
    with engine.begin() as conn:
        conn.execute(text("PRAGMA foreign_keys=ON"))
        conn.execute(text("DELETE FROM tags WHERE id = 1"))
        assert conn.execute(text("SELECT tag_id FROM clip_tags")).scalars().all() == [2]
        conn.execute(text("DELETE FROM clips"))
        assert conn.execute(text("SELECT count(*) FROM clip_tags")).scalar() == 0
        assert conn.execute(text("SELECT count(*) FROM tags")).scalar() == 1
    command.downgrade(cfg, "mvp0017")
    assert not {"tags", "clip_tags"} & set(inspect(create_engine(url)).get_table_names())


def test_standalone_flag_migration_keeps_matches_and_downgrade_drops_carriers(tmp_path):
    from sqlalchemy import text

    url = f"sqlite:///{tmp_path / 'm.db'}"
    cfg = _config(url)
    command.upgrade(cfg, "mvp0018")
    engine = create_engine(url)
    assert "standalone" not in {c["name"] for c in inspect(engine).get_columns("matches")}
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO matches (id, date, level, team_a_name, team_a_color, team_b_name, team_b_color) "
                          "VALUES (1, '2026-10-28', 'II liga', 'A', '', 'B', '')"))
    command.upgrade(cfg, "head")
    with engine.begin() as conn:
        assert conn.execute(text("SELECT standalone FROM matches WHERE id = 1")).scalar() == 0
        conn.execute(text("INSERT INTO matches (id, date, level, team_a_name, team_a_color, team_b_name, team_b_color, "
                          "standalone) VALUES (2, '2026-11-01', 'II liga', '', '', '', '', 1)"))
        assert compare_metadata(MigrationContext.configure(conn), Base.metadata) == []
    command.downgrade(cfg, "mvp0018")
    assert "standalone" not in {c["name"] for c in inspect(create_engine(url)).get_columns("matches")}
    with engine.connect() as conn:
        assert conn.execute(text("SELECT id FROM matches")).scalars().all() == [1]


WORKSPACE_SCOPED = ("matches", "self_assessments", "training_sets", "training_groups", "upload_sessions", "sessions")

# One row or more in every table that mvp0020 rebuilds or that hangs off one of them.
BEFORE_WORKSPACES = [
    "INSERT INTO users (id, email, name, is_active) VALUES (1, 'all@b.pl', 'All', 1), (2, 'coach@b.pl', 'Coach', 1), "
    "(3, 'ref@b.pl', 'Ref', 1), (4, 'admin@b.pl', 'Admin', 1), (5, 'gone@b.pl', 'Gone', 0)",
    "INSERT INTO user_roles (user_id, role) VALUES (1, 'admin'), (1, 'coach'), (1, 'referee'), (2, 'coach'), "
    "(3, 'referee'), (4, 'admin'), (5, 'coach'), (5, 'referee')",
    "INSERT INTO sessions (id, user_id, token_hash, csrf_token, expires_at) VALUES (1, 1, 't', 'c', '2030-01-01')",
    "INSERT INTO matches (id, date, level, team_a_name, team_a_color, team_b_name, team_b_color, created_by, "
    "standalone) VALUES (1, '2026-10-28', 'II liga', 'A', '', 'B', '', 1, 0), "
    "(2, '2026-11-01', 'II liga', '', '', '', '', 3, 1)",
    "INSERT INTO match_officials (id, match_id, function, user_id) VALUES (1, 1, 'CC', 3)",
    "INSERT INTO match_scoresheets (match_id, path, original_filename, content_type, size_bytes) "
    "VALUES (1, 'scoresheets/x', 'p.pdf', 'application/pdf', 1)",
    "INSERT INTO videos (id, match_id, size_bytes, content, status, label, original_filename) "
    "VALUES (1, 1, 1, 'full', 'ready', '', '')",
    "INSERT INTO period_marks (video_id, period, time_sec) VALUES (1, 'Q1', 0)",
    "INSERT INTO clips (id, match_id, video_id, author_id, official_id, whole_team, time_sec, margin_before, "
    "margin_after, description, status, clip_version) VALUES (1, 1, 1, 3, 1, 0, 10, 15, 15, 'Opis', 'cut', 1)",
    "INSERT INTO tags (id, code, name, position) VALUES (1, 'DW', 'Double whistle', 10)",
    "INSERT INTO clip_tags VALUES (1, 1)",
    "INSERT INTO jobs (type, status, progress, video_id, clip_id) VALUES ('cut', 'done', 1, 1, 1)",
    "INSERT INTO ratings (clip_id, coach_id, verdict, comment) VALUES (1, 2, 'correct', 'ok')",
    "INSERT INTO comments (clip_id, author_id, body) VALUES (1, 2, 'Klip')",
    "INSERT INTO comments (match_id, author_id, body) VALUES (1, 2, 'Mecz')",
    "INSERT INTO sheets (id, match_id, coach_id) VALUES (1, 1, 2)",
    "INSERT INTO sheet_columns (id, sheet_id, position, function, official_name) VALUES (1, 1, 0, 'CC', 'Ref')",
    "INSERT INTO sheet_rows (id, sheet_id, position, name) VALUES (1, 1, 0, 'Mechanika')",
    "INSERT INTO sheet_cells (row_id, column_id, text) VALUES (1, 1, 'ok')",
    "INSERT INTO self_assessments (id, match_id, user_id, opinion) VALUES (1, 1, 3, 'Opinia'), (2, NULL, 3, 'Obcy')",
    "INSERT INTO self_assessment_clips (self_assessment_id, clip_id, position) VALUES (1, 1, 0)",
    "INSERT INTO training_groups (id, name, created_by) VALUES (1, 'G', 2)",
    "INSERT INTO group_members (group_id, user_id, role) VALUES (1, 2, 'coach'), (1, 3, 'referee')",
    "INSERT INTO training_sets (id, name, created_by) VALUES (1, 'Zestaw', 2)",
    "INSERT INTO training_set_clips (set_id, clip_id, position) VALUES (1, 1, 1)",
    "INSERT INTO training_set_groups (set_id, group_id) VALUES (1, 1)",
    "INSERT INTO notifications (recipient_id, kind, match_id, clip_id) VALUES (3, 'clip_comment', 1, 1)",
    "INSERT INTO notifications (recipient_id, kind, group_id) VALUES (3, 'group_added', 1)",
    "INSERT INTO notifications (recipient_id, kind, self_assessment_id) VALUES (2, 'self_assessment', 2)",
    "INSERT INTO share_links (id, token_hash, created_by, expires_at, video_id) VALUES (1, 'h', 1, '2030-01-01', NULL)",
    "INSERT INTO share_link_clips VALUES (1, 1, 1)",
    "INSERT INTO upload_sessions (id, user_id, match_id, filename, size_bytes, offset_bytes, reserved_bytes, "
    "metadata_json, notes) VALUES ('abc', 3, 1, 'm.mp4', 10, 5, 0, '{}', 'n'), ('def', 3, NULL, 'n.mp4', 1, 0, 0, '{}', '')",
]


def _schema_and_rows(engine, columns=None):
    """With `columns` (from an earlier call) rows are read through the same column list, so they stay comparable."""
    from sqlalchemy import text

    inspector = inspect(engine)
    schema, rows = {}, {}
    with engine.connect() as conn:
        for table in sorted(set(inspector.get_table_names()) - {"alembic_version"}):
            info = conn.exec_driver_sql(f"PRAGMA table_info({table})").all()
            indexes = conn.exec_driver_sql(f"PRAGMA index_list({table})").all()
            schema[table] = {
                "columns": {tuple(c[1:]) for c in info},
                "foreign_keys": {(f[2], f[3], f[4], f[6]) for f in
                                 conn.exec_driver_sql(f"PRAGMA foreign_key_list({table})")},
                "indexes": {(i[2], tuple(c[2] for c in conn.exec_driver_sql(f"PRAGMA index_info({i[1]})")))
                            for i in indexes},
                "checks": {(c["name"], c["sqltext"]) for c in inspector.get_check_constraints(table)},
            }
            names = (columns or {}).get(table) or [c[1] for c in info]
            rows[table] = sorted((tuple(r) for r in conn.execute(text(f"SELECT {', '.join(names)} FROM {table}"))),
                                 key=repr)
    return schema, rows


@pytest.fixture()
def foreign_keys_on():
    """Every connection Alembic opens starts like the app's own (app/db.py)."""
    def enable(dbapi_conn, _record):
        dbapi_conn.execute("PRAGMA foreign_keys=ON")

    event.listen(Engine, "connect", enable)
    yield
    event.remove(Engine, "connect", enable)


def test_workspaces_migration_keeps_all_data_and_fills_the_default_workspace(tmp_path, foreign_keys_on):
    from sqlalchemy import text

    url = f"sqlite:///{tmp_path / 'm.db'}"
    cfg = _config(url)
    command.upgrade(cfg, "mvp0019")
    engine = create_engine(url)
    with engine.begin() as conn:
        for statement in BEFORE_WORKSPACES:
            conn.exec_driver_sql(statement)
    old_schema, old_rows = _schema_and_rows(engine)
    columns = {table: [c[0] for c in sorted(info["columns"])] for table, info in old_schema.items()}
    old_schema, old_rows = _schema_and_rows(engine, columns)
    assert all(old_rows[table] for table in WORKSPACE_SCOPED)

    command.upgrade(cfg, "mvp0020")
    engine = create_engine(url)
    schema, rows = _schema_and_rows(engine, columns)
    for table, before in old_schema.items():
        assert rows[table] == old_rows[table], table
        added = schema[table]["columns"] - before["columns"]
        assert before["columns"] <= schema[table]["columns"], table
        assert before["foreign_keys"] <= schema[table]["foreign_keys"], table
        assert (schema[table]["indexes"], schema[table]["checks"]) == (before["indexes"], before["checks"]), table
        assert [c[0] for c in added] == (["workspace_id"] if table in WORKSPACE_SCOPED else []), table
    with engine.connect() as conn:
        assert conn.exec_driver_sql("PRAGMA foreign_key_check").all() == []
        assert conn.execute(text("SELECT id, name, coordinator_id, archived_at FROM workspaces")).all() == [
            (1, "PZK", None, None)]
        assert conn.execute(text("SELECT workspace_id, user_id, status FROM workspace_members ORDER BY user_id")
                            ).all() == [(1, user_id, "active") for user_id in (1, 2, 3, 4, 5)]
        assert conn.execute(text("SELECT user_id, role FROM workspace_member_roles ORDER BY user_id, role")).all() == [
            (1, "coach"), (1, "referee"), (2, "coach"), (3, "referee"), (5, "coach"), (5, "referee")]
        for table in WORKSPACE_SCOPED:
            expected = {None} if table == "sessions" else {1}
            assert set(conn.execute(text(f"SELECT workspace_id FROM {table}")).scalars()) == expected, table

    command.downgrade(cfg, "mvp0019")
    engine = create_engine(url)
    assert _schema_and_rows(engine, columns) == (old_schema, old_rows)
    with engine.connect() as conn:
        assert conn.exec_driver_sql("PRAGMA foreign_key_check").all() == []
    command.upgrade(cfg, "head")
    with create_engine(url).connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM workspace_members")).scalar() == 5
        assert compare_metadata(MigrationContext.configure(conn), Base.metadata) == []


# What an installation between stages 1 and 4 can hold on top of the data above: rows that the mirroring missed, and
# a second workspace (only possible by hand so far) whose roles user_roles knows nothing about.
BEFORE_MEMBER_ROLES = [
    # account 2: a role change that reached user_roles but not the membership, in both directions
    "DELETE FROM workspace_member_roles WHERE user_id = 2",
    "INSERT INTO workspace_member_roles VALUES (1, 2, 'referee')",
    # account 3: no membership at all
    "DELETE FROM workspace_members WHERE user_id = 3",
    # account 6: in both workspaces, referee in the first and coach in the second
    "INSERT INTO users (id, email, name, is_active) VALUES (6, 'two@b.pl', 'Two', 1)",
    "INSERT INTO workspaces (id, name) VALUES (2, 'RC 2026/27')",
    "INSERT INTO workspace_members (workspace_id, user_id, status) VALUES (1, 6, 'active'), (2, 6, 'active')",
    "INSERT INTO workspace_member_roles VALUES (1, 6, 'referee'), (2, 6, 'coach')",
    "INSERT INTO user_roles (user_id, role) VALUES (6, 'referee')",
    # account 7: only in the second workspace
    "INSERT INTO users (id, email, name, is_active) VALUES (7, 'other@b.pl', 'Other', 1)",
    "INSERT INTO workspace_members (workspace_id, user_id, status) VALUES (2, 7, 'active')",
    "INSERT INTO workspace_member_roles VALUES (2, 7, 'referee')",
]


def test_member_roles_migration_moves_coach_and_referee_to_the_memberships_and_back(tmp_path, foreign_keys_on):
    url = f"sqlite:///{tmp_path / 'm.db'}"
    cfg = _config(url)
    command.upgrade(cfg, "mvp0019")
    with create_engine(url).begin() as conn:
        for statement in BEFORE_WORKSPACES:
            conn.exec_driver_sql(statement)
    command.upgrade(cfg, "mvp0020")
    with create_engine(url).begin() as conn:
        for statement in BEFORE_MEMBER_ROLES:
            conn.exec_driver_sql(statement)

    def rows(sql):
        with create_engine(url).connect() as conn:
            assert conn.exec_driver_sql("PRAGMA foreign_key_check").all() == []
            return [tuple(r) for r in conn.exec_driver_sql(sql)]

    global_roles = "SELECT user_id, role FROM user_roles ORDER BY user_id, role"
    member_roles = "SELECT workspace_id, user_id, role FROM workspace_member_roles ORDER BY 1, 2, 3"
    members = "SELECT workspace_id, user_id, status FROM workspace_members ORDER BY 1, 2"
    expected_members = [(1, n, "active") for n in (1, 2, 3, 4, 5, 6)] + [(2, 6, "active"), (2, 7, "active")]
    expected_roles = [(1, 1, "coach"), (1, 1, "referee"), (1, 2, "coach"), (1, 3, "referee"), (1, 5, "coach"),
                      (1, 5, "referee"), (1, 6, "referee"), (2, 6, "coach"), (2, 7, "referee")]

    command.upgrade(cfg, "head")
    assert rows(global_roles) == [(1, "admin"), (4, "admin")]
    assert rows(members) == expected_members
    assert rows(member_roles) == expected_roles
    with create_engine(url).connect() as conn:
        assert compare_metadata(MigrationContext.configure(conn), Base.metadata) == []

    command.downgrade(cfg, "mvp0020")
    restored = [(1, "admin"), (1, "coach"), (1, "referee"), (2, "coach"), (3, "referee"), (4, "admin"), (5, "coach"),
                (5, "referee"), (6, "coach"), (6, "referee"), (7, "referee")]
    assert rows(global_roles) == restored
    assert rows(member_roles) == expected_roles

    command.upgrade(cfg, "head")  # the union from the downgrade must not spread roles between workspaces
    assert rows(global_roles) == [(1, "admin"), (4, "admin")]
    assert rows(member_roles) == expected_roles


def test_member_roles_downgrade_does_not_turn_a_pending_role_into_a_global_one(tmp_path, foreign_keys_on):
    url = f"sqlite:///{tmp_path / 'm.db'}"
    cfg = _config(url)
    command.upgrade(cfg, "head")
    with create_engine(url).begin() as conn:
        conn.exec_driver_sql("INSERT INTO users (id, email, name, is_active) VALUES (1, 'p@b.pl', 'P', 1)")
        conn.exec_driver_sql("INSERT INTO workspace_members (workspace_id, user_id, status) VALUES (1, 1, 'pending')")
        conn.exec_driver_sql("INSERT INTO workspace_member_roles VALUES (1, 1, 'referee')")
    command.downgrade(cfg, "mvp0020")
    with create_engine(url).connect() as conn:
        assert conn.exec_driver_sql("SELECT * FROM user_roles").all() == []


def test_invites_migration_is_additive_and_the_downgrade_drops_what_older_code_cannot_handle(tmp_path,
                                                                                             foreign_keys_on):
    url = f"sqlite:///{tmp_path / 'm.db'}"
    cfg = _config(url)
    command.upgrade(cfg, "mvp0019")
    with create_engine(url).begin() as conn:
        for statement in BEFORE_WORKSPACES:
            conn.exec_driver_sql(statement)
    command.upgrade(cfg, "mvp0021")
    old_schema, old_rows = _schema_and_rows(create_engine(url))
    columns = {table: [c[0] for c in sorted(info["columns"])] for table, info in old_schema.items()}
    old_schema, old_rows = _schema_and_rows(create_engine(url), columns)

    command.upgrade(cfg, "head")
    _schema, rows = _schema_and_rows(create_engine(url), columns)
    assert {table: rows[table] for table in old_rows} == old_rows
    assert set(rows) - set(old_rows) == {"workspace_invites", "workspace_registrations"}
    with create_engine(url).connect() as conn:
        assert conn.exec_driver_sql("PRAGMA foreign_key_check").all() == []
        assert compare_metadata(MigrationContext.configure(conn), Base.metadata) == []

    with create_engine(url).begin() as conn:
        for statement in (
                "INSERT INTO users (id, email, name, is_active) VALUES (9, 'new@b.pl', 'New', 1)",
                "INSERT INTO workspace_members (workspace_id, user_id, status) VALUES (1, 9, 'pending')",
                "INSERT INTO workspace_member_roles VALUES (1, 9, 'referee')",
                "INSERT INTO workspace_invites (id, workspace_id, token_hash, expires_at) "
                "VALUES (1, 1, 'i', '2030-01-01')",
                "INSERT INTO workspace_registrations (invite_id, email, token_hash, expires_at) "
                "VALUES (1, 'x@b.pl', 'r', '2030-01-01')",
                "INSERT INTO notifications (recipient_id, kind, actor_id, workspace_id) VALUES (1, 'join_request', 9, 1)",
                "INSERT INTO password_reset_requests (kind, email_key, ip, mailed, requested_at, invite_id) "
                "VALUES ('join_mail', 'k', 'ip', 1, '2030-01-01', 1)"):
            conn.exec_driver_sql(statement)

    command.downgrade(cfg, "mvp0021")
    schema, rows = _schema_and_rows(create_engine(url), columns)
    assert schema == old_schema
    added_account = {"users"}  # the account stays, only its request goes
    assert {table for table in rows if rows[table] != old_rows[table]} == added_account
    with create_engine(url).connect() as conn:
        assert conn.exec_driver_sql("PRAGMA foreign_key_check").all() == []
    command.upgrade(cfg, "head")
    with create_engine(url).connect() as conn:
        assert compare_metadata(MigrationContext.configure(conn), Base.metadata) == []


@pytest.mark.parametrize("named", [True, False], ids=["with-RC", "without-RC"])
def test_self_assessment_form_migration_moves_the_members_standalone_sheets(tmp_path, named):
    from sqlalchemy import text

    url = f"sqlite:///{tmp_path / 'm.db'}"
    cfg = _config(url)
    command.upgrade(cfg, "mvp0022")
    engine = create_engine(url)
    name = "RC 2026/27" if named else "RC 2025/26"
    with engine.begin() as conn:
        for i in (1, 2, 3):  # 1 is a member, 2 is not, 3 only asked to join
            conn.execute(text(f"INSERT INTO users (id, email, name, is_active) VALUES ({i}, 'u{i}@b.pl', 'U', 1)"))
        conn.execute(text(f"INSERT INTO workspaces (id, name) VALUES (2, '{name}')"))
        conn.execute(text("INSERT INTO workspace_members (workspace_id, user_id, status) VALUES "
                          "(1, 1, 'active'), (2, 1, 'active'), (1, 2, 'active'), (2, 3, 'pending')"))
        conn.execute(text("INSERT INTO matches (id, date, level, team_a_name, team_a_color, team_b_name, "
                          "team_b_color, workspace_id) VALUES (1, '2026-10-28', '', '', '', '', '', 1)"))
        conn.execute(text(
            "INSERT INTO self_assessments (id, match_id, user_id, workspace_id, status) VALUES "
            "(1, NULL, 1, 1, 'draft'), (2, NULL, 1, 1, 'submitted'), (3, 1, 1, 1, 'draft'), "
            "(4, NULL, 2, 1, 'draft'), (5, NULL, 3, 1, 'draft')"))
    command.upgrade(cfg, "head")

    def state():
        with engine.connect() as conn:
            forms = dict(conn.execute(text("SELECT id, self_assessment_form FROM workspaces")).all())
            sheets = dict(conn.execute(text("SELECT id, workspace_id FROM self_assessments")).all())
        return forms, sheets

    moved = 2 if named else 1
    assert state() == ({1: 0, 2: int(named)}, {1: moved, 2: moved, 3: 1, 4: 1, 5: 1})
    with engine.connect() as conn:
        assert compare_metadata(MigrationContext.configure(conn), Base.metadata) == []
    command.downgrade(cfg, "mvp0022")
    assert "self_assessment_form" not in {c["name"] for c in inspect(create_engine(url)).get_columns("workspaces")}
    with engine.connect() as conn:
        assert conn.execute(text("SELECT workspace_id FROM self_assessments WHERE id = 1")).scalar() == moved
        assert conn.execute(text("SELECT count(*) FROM workspace_members")).scalar() == 4
