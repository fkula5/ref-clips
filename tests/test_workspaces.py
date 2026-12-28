"""The default workspace mirrors accounts and their coach/referee roles (user_roles is still the source of truth)."""
import pytest
from sqlalchemy import select

from app import accounts
from app.models import (DEFAULT_WORKSPACE_ID, Match, TrainingGroup, TrainingSet, Workspace, WorkspaceMember,
                        WorkspaceMemberRole)
from tests.helpers import PASSWORD, make_match, make_user


def _membership(db, user):
    status = db.scalars(select(WorkspaceMember.status).where(
        WorkspaceMember.workspace_id == DEFAULT_WORKSPACE_ID, WorkspaceMember.user_id == user.id)).all()
    roles = db.scalars(select(WorkspaceMemberRole.role).where(
        WorkspaceMemberRole.workspace_id == DEFAULT_WORKSPACE_ID, WorkspaceMemberRole.user_id == user.id)).all()
    return status, set(roles)


def test_a_database_built_from_the_models_has_the_default_workspace(db):
    assert [(w.id, w.name) for w in db.scalars(select(Workspace))] == [(1, "PZK")]


@pytest.mark.parametrize(("roles", "expected"), [
    (["referee"], {"referee"}), (["coach", "referee"], {"coach", "referee"}), (["admin"], set()),
    (["admin", "coach"], {"coach"}),
])
def test_a_new_account_joins_the_default_workspace(db, roles, expected):
    user = accounts.create_user(db, email="new@example.com", name="Nowy", roles=roles)
    assert _membership(db, user) == (["active"], expected)


def test_role_changes_are_mirrored(db):
    make_user(db, ["admin"], email="admin@example.com")
    user = make_user(db, ["referee"])
    for roles, expected in ((["coach", "referee"], {"coach", "referee"}), (["coach"], {"coach"}),
                            (["admin"], set()), (["referee"], {"referee"})):
        accounts.update_roles(db, user, roles)
        assert _membership(db, user) == (["active"], expected)


def test_deactivation_keeps_the_membership(db):
    user = make_user(db, ["referee"])
    accounts.set_active(db, user, False)
    assert _membership(db, user) == (["active"], {"referee"})


def test_ensure_admin_covers_both_a_new_and_a_promoted_account(db):
    created, _ = accounts.ensure_admin(db, email="boss@example.com", name="Boss", password=PASSWORD)
    assert _membership(db, created) == (["active"], set())
    coach = make_user(db, ["coach"])
    accounts.ensure_admin(db, email=coach.email, name=coach.name, password=PASSWORD)
    assert _membership(db, coach) == (["active"], {"coach"})


def test_a_role_change_does_not_add_a_removed_account_back(db):
    user = make_user(db, ["referee"])
    db.delete(db.get(WorkspaceMember, (DEFAULT_WORKSPACE_ID, user.id)))
    db.commit()
    accounts.update_roles(db, user, ["coach"])
    assert _membership(db, user) == ([], set())


def test_content_saved_without_a_workspace_lands_in_the_default_one(db):
    match = make_match(db)
    group, training_set = TrainingGroup(name="G"), TrainingSet(name="Z")
    db.add_all([group, training_set])
    db.commit()
    assert [db.get(Match, match.id).workspace_id, group.workspace_id, training_set.workspace_id] == [1, 1, 1]
