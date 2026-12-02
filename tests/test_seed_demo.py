"""scripts/seed_demo.py writes fictional data: it must not run against a real database by accident."""
import importlib.util
from pathlib import Path

import pytest

from app import config
from tests.helpers import make_match, make_user

SPEC = importlib.util.spec_from_file_location("seed_demo", Path(__file__).resolve().parent.parent / "scripts" / "seed_demo.py")
seed_demo = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(seed_demo)


@pytest.mark.parametrize(("email", "expected"), [
    ("sedzia@example.test", True), ("a@example.com", True), ("a@sub.example.org", True), ("A@EXAMPLE.NET", True),
    ("a@host.invalid", True), ("a@x.localhost", True), ("jan.kowalski@gmail.com", False), ("a@notexample.com", False),
    ("a@example.com.pl", False), ("a@refclips.pl", False), ("", False),
])
def test_only_reserved_test_domains_pass(email, expected):
    assert seed_demo.is_test_address(email) is expected


def test_a_clean_throwaway_database_passes(db):
    assert seed_demo.guard_problems(db, "sedzia@example.test") == []


def test_real_matches_a_real_address_and_a_production_config_each_refuse(db, monkeypatch):
    make_match(db)
    assert any("meczów" in p for p in seed_demo.guard_problems(db, "sedzia@example.test"))
    assert any("nie jest adresem testowym" in p for p in seed_demo.guard_problems(db, "jan@gmail.com"))
    monkeypatch.setattr(config, "COOKIE_SECURE", True)
    assert any("produkcyjn" in p for p in seed_demo.guard_problems(db, "sedzia@example.test"))
    monkeypatch.setattr(config, "COOKIE_SECURE", False)
    monkeypatch.setattr(config, "PUBLIC_URL", "https://refclips.pl")
    assert any("produkcyjn" in p for p in seed_demo.guard_problems(db, "sedzia@example.test"))


def test_seed_refuses_before_writing_anything_unless_forced(db, monkeypatch):
    make_user(db, ["referee"], email="prawdziwy@gmail.com")
    make_match(db)
    monkeypatch.setattr(seed_demo, "render_recording", lambda _output: pytest.fail("rendering started"))
    with pytest.raises(SystemExit) as refused:
        seed_demo.seed_demo("prawdziwy@gmail.com")
    assert "--allow-non-empty-database" in str(refused.value) and "meczów" in str(refused.value)

    def stop(_output):
        raise RuntimeError("past the guard")

    monkeypatch.setattr(seed_demo, "render_recording", stop)
    with pytest.raises(RuntimeError, match="past the guard"):
        seed_demo.seed_demo("prawdziwy@gmail.com", allow_non_empty=True)
